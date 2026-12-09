"""Camera intrinsics from Qualisys QTM RT protocol calibration XML.

The team standardises camera intrinsics on the calibration XML that QTM returns
for ``GetParameters Calibration`` (https://docs.qualisys.com/qtm-rt-protocol/).
Both the bare ``<calibration>`` document (as in a ``.qca`` file) and one wrapped
in ``<QTM_Parameters_Ver_X.YY>`` are accepted::

    <calibration calibrated="true" type="regular" ...>
      <results std-dev="..." .../>
      <cameras>
        <camera serial="cam1" model="..." active="1" calibrated="true" ...>
          <fov_video left="0" top="0" right="1919" bottom="1079"/>
          <transform x="..." y="..." z="..." r11="..." ... r33="..."/>
          <intrinsic focalLength="..." sensorMinU="..." sensorMaxU="..."
                     sensorMinV="..." sensorMaxV="..." focalLengthU="..."
                     focalLengthV="..." centerPointU="..." centerPointV="..."
                     skew="..." radialDistortion1="..." radialDistortion2="..."
                     radialDistortion3="..." tangentalDistortion1="..."
                     tangentalDistortion2="..."/>
        </camera>
      </cameras>
    </calibration>

Element and attribute names are matched case-insensitively, and the
``tangental``/``tangential`` spellings are both accepted, so hand-written files
do not fail on capitalisation.

Conversion to OpenCV (see ``opencv_intrinsics``) uses these assumptions, which
still need checking against real QTM exports. Each one is a named constant or
a single line below:

- focalLengthU/V, centerPointU/V and skew are in QTM sub-pixels, with
  ``SUBPIXELS_PER_PIXEL`` (64) sub-pixels per sensor pixel.
- fov_video is in sensor pixels; the decoded video's pixel (0, 0) is the sensor
  pixel (fov_video.left, fov_video.top), and the video is not rescaled.
- radialDistortion1-3 and tangentalDistortion1-2 are Brown-Conrady k1-k3 and p1-p2
  on normalised image coordinates, the same model OpenCV uses.

The ``<transform>`` (camera position in mm, rotation r11..r33 as row, col) is
parsed but not used: our world frame is the flight-log ENU frame, not QTM's lab
frame.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SUBPIXELS_PER_PIXEL = 64.0
MM_TO_M = 1e-3

_FALSE = {"false", "0", "no"}


class QtmXmlError(ValueError):
    """A QTM calibration XML document is malformed or cannot be used."""


@dataclass(frozen=True)
class QtmFov:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left + 1

    @property
    def height(self) -> int:
        return self.bottom - self.top + 1


@dataclass(frozen=True)
class QtmIntrinsic:
    """Raw ``<intrinsic>`` values, in the units QTM writes them."""

    focal_length_mm: float | None
    sensor_min_u: float | None
    sensor_max_u: float | None
    sensor_min_v: float | None
    sensor_max_v: float | None
    focal_length_u: float
    focal_length_v: float
    center_point_u: float
    center_point_v: float
    skew: float
    radial: tuple[float, float, float]
    tangential: tuple[float, float]


@dataclass(frozen=True)
class QtmTransform:
    position_mm: np.ndarray  # (3,)
    rotation: np.ndarray     # (3, 3), element [i, j] = r{i+1}{j+1}

    @property
    def position_m(self) -> np.ndarray:
        return self.position_mm * MM_TO_M


@dataclass(frozen=True)
class QtmCamera:
    serial: str
    model: str
    active: bool
    calibrated: bool
    intrinsic: QtmIntrinsic
    fov_video: QtmFov | None
    fov_marker: QtmFov | None
    transform: QtmTransform | None
    attributes: dict = field(default_factory=dict)


@dataclass(frozen=True)
class QtmCalibration:
    calibrated: bool
    attributes: dict
    cameras: list[QtmCamera]

    def camera(self, name: str | None = None) -> QtmCamera:
        """The only camera, or the camera whose serial equals ``name``."""
        if name is not None:
            matches = [c for c in self.cameras if c.serial == name]
            if len(matches) == 1:
                return matches[0]
        if len(self.cameras) == 1:
            return self.cameras[0]
        serials = ", ".join(c.serial or "<no serial>" for c in self.cameras)
        raise QtmXmlError(
            f"Calibration XML lists {len(self.cameras)} cameras ({serials}); "
            f"none has serial {name!r}. Supply one camera per file or set serial to the camera folder name.")


# --------------------------------------------------------------------- parsing

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _attrs(element: ET.Element) -> dict[str, str]:
    """Attribute names lower-cased, so ``focalLength`` and ``focallength`` match."""
    return {_local(k): v for k, v in element.attrib.items()}


def _child(element: ET.Element, name: str) -> ET.Element | None:
    for child in element:
        if _local(child.tag) == name:
            return child
    return None


def _float(attrs: dict[str, str], name: str, where: str, *, default: float | None = None,
           required: bool = True) -> float | None:
    raw = attrs.get(name.lower())
    if raw is None or raw.strip() == "":
        if default is not None or not required:
            return default
        raise QtmXmlError(f"{where}: missing attribute {name}.")
    try:
        value = float(raw)
    except ValueError:
        raise QtmXmlError(f"{where}: attribute {name}={raw!r} is not a number.") from None
    if not np.isfinite(value):
        raise QtmXmlError(f"{where}: attribute {name} is not finite.")
    return value


def _flag(attrs: dict[str, str], name: str) -> bool:
    """QTM writes true/false or 1/0; an absent flag counts as true."""
    return attrs.get(name, "true").strip().lower() not in _FALSE


def _parse_fov(element: ET.Element | None, where: str) -> QtmFov | None:
    if element is None:
        return None
    attrs = _attrs(element)
    values = [_float(attrs, k, where) for k in ("left", "top", "right", "bottom")]
    if any(v != int(v) for v in values):
        raise QtmXmlError(f"{where}: field of view bounds must be whole pixels.")
    fov = QtmFov(*(int(v) for v in values))
    if fov.width <= 0 or fov.height <= 0:
        raise QtmXmlError(f"{where}: field of view has no area (right < left or bottom < top).")
    return fov


def _parse_intrinsic(element: ET.Element | None, where: str) -> QtmIntrinsic:
    if element is None:
        raise QtmXmlError(f"{where}: missing <intrinsic> element.")
    a = _attrs(element)
    w = f"{where}/intrinsic"

    def tangential(i: int) -> float:
        for spelling in ("tangentalDistortion", "tangentialDistortion"):
            if f"{spelling}{i}".lower() in a:
                return _float(a, f"{spelling}{i}", w)
        return 0.0

    return QtmIntrinsic(
        focal_length_mm=_float(a, "focalLength", w, required=False),
        sensor_min_u=_float(a, "sensorMinU", w, required=False),
        sensor_max_u=_float(a, "sensorMaxU", w, required=False),
        sensor_min_v=_float(a, "sensorMinV", w, required=False),
        sensor_max_v=_float(a, "sensorMaxV", w, required=False),
        focal_length_u=_float(a, "focalLengthU", w),
        focal_length_v=_float(a, "focalLengthV", w),
        center_point_u=_float(a, "centerPointU", w),
        center_point_v=_float(a, "centerPointV", w),
        skew=_float(a, "skew", w, default=0.0),
        radial=tuple(_float(a, f"radialDistortion{i}", w, default=0.0) for i in (1, 2, 3)),
        tangential=(tangential(1), tangential(2)),
    )


def _parse_transform(element: ET.Element | None, where: str) -> QtmTransform | None:
    if element is None:
        return None
    a = _attrs(element)
    w = f"{where}/transform"
    position = np.array([_float(a, k, w) for k in ("x", "y", "z")], dtype=np.float64)
    rotation = np.array([[_float(a, f"r{i}{j}", w) for j in (1, 2, 3)] for i in (1, 2, 3)], dtype=np.float64)
    return QtmTransform(position, rotation)


def _parse_camera(element: ET.Element, index: int) -> QtmCamera:
    attrs = _attrs(element)
    serial = attrs.get("serial", "").strip()
    where = f"camera {serial}" if serial else f"camera #{index + 1}"
    return QtmCamera(
        serial=serial,
        model=attrs.get("model", "").strip(),
        active=_flag(attrs, "active"),
        calibrated=_flag(attrs, "calibrated"),
        intrinsic=_parse_intrinsic(_child(element, "intrinsic"), where),
        fov_video=_parse_fov(_child(element, "fov_video"), f"{where}/fov_video"),
        fov_marker=_parse_fov(_child(element, "fov_marker"), f"{where}/fov_marker"),
        transform=_parse_transform(_child(element, "transform"), where),
        attributes=attrs,
    )


def _find_calibration(root: ET.Element) -> ET.Element:
    if _local(root.tag) == "calibration":
        return root
    if _local(root.tag).startswith("qtm_parameters"):
        found = _child(root, "calibration")
        if found is not None:
            return found
    raise QtmXmlError(
        f"Expected a QTM <calibration> document (optionally inside <QTM_Parameters_Ver_...>), got <{_local(root.tag)}>.")


def parse_qtm_calibration(source: str | bytes | Path) -> QtmCalibration:
    """Parse QTM calibration XML from a path, or from XML text or bytes."""
    if isinstance(source, Path):
        where = str(source)
        data = source.read_bytes()
    else:
        where = "calibration XML"
        data = source.encode() if isinstance(source, str) else source
    # QTM output never needs a DTD; refusing one rules out entity-expansion tricks
    # in uploaded files.
    if re.search(rb"<!(DOCTYPE|ENTITY)", data, re.IGNORECASE):
        raise QtmXmlError(f"{where}: DTDs and entity declarations are not allowed.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise QtmXmlError(f"{where}: not well-formed XML ({exc}).") from None
    calibration = _find_calibration(root)
    attrs = _attrs(calibration)
    cameras_el = _child(calibration, "cameras")
    camera_els = [c for c in cameras_el if _local(c.tag) == "camera"] if cameras_el is not None else []
    if not camera_els:
        raise QtmXmlError(f"{where}: no <cameras>/<camera> entries.")
    cameras = [_parse_camera(el, i) for i, el in enumerate(camera_els)]
    return QtmCalibration(calibrated=_flag(attrs, "calibrated"), attributes=attrs, cameras=cameras)


# ------------------------------------------------------------------ conversion

def opencv_intrinsics(camera: QtmCamera) -> tuple[np.ndarray, np.ndarray, tuple[int, int]]:
    """Return ``(K, dist, (width, height))`` in decoded-video pixels.

    ``dist`` is in OpenCV order ``[k1, k2, p1, p2, k3]``.
    """
    name = camera.serial or "camera"
    if camera.fov_video is None:
        raise QtmXmlError(f"{name}: <fov_video> is required to place the principal point in video pixels.")
    i, fov, s = camera.intrinsic, camera.fov_video, SUBPIXELS_PER_PIXEL
    fx, fy = i.focal_length_u / s, i.focal_length_v / s
    cx, cy = i.center_point_u / s - fov.left, i.center_point_v / s - fov.top
    if fx <= 0 or fy <= 0:
        raise QtmXmlError(f"{name}: focal lengths must be positive (got fx={fx:g}, fy={fy:g} px).")
    if not (0 < cx < fov.width and 0 < cy < fov.height):
        raise QtmXmlError(
            f"{name}: principal point ({cx:.1f}, {cy:.1f}) px falls outside the {fov.width}x{fov.height} video. "
            f"Values must be QTM sub-pixels ({s:g} per pixel), and fov_video must be in sensor pixels.")
    K = np.array([[fx, i.skew / s, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]], dtype=np.float64)
    k1, k2, k3 = i.radial
    p1, p2 = i.tangential
    dist = np.array([k1, k2, p1, p2, k3], dtype=np.float64)
    return K, dist, (fov.width, fov.height)


def load_qtm_intrinsics(path: Path, camera_name: str | None = None) -> tuple[np.ndarray, np.ndarray, tuple[int, int]]:
    """Read one camera's OpenCV intrinsics from a QTM calibration XML file.

    A file with several cameras must contain one whose serial is ``camera_name``.
    Files or cameras that QTM marks as not calibrated are rejected.
    """
    calibration = parse_qtm_calibration(Path(path))
    if not calibration.calibrated:
        raise QtmXmlError(f"{path}: calibration is marked calibrated=false.")
    camera = calibration.camera(camera_name)
    if not camera.calibrated:
        raise QtmXmlError(f"{path}: camera {camera.serial or camera_name!r} is marked calibrated=false.")
    try:
        return opencv_intrinsics(camera)
    except QtmXmlError as exc:
        raise QtmXmlError(f"{path}: {exc}") from None
