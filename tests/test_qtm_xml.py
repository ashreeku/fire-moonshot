import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from firetrack.calibrate_logs import _image_space_K, load_camera_clips, QTM_INTRINSICS
from firetrack.calibration_priors import load_priors
from firetrack.calibration_solver import Priors
from firetrack.qtm_xml import (
    SUBPIXELS_PER_PIXEL, QtmXmlError, load_qtm_intrinsics, opencv_intrinsics, parse_qtm_calibration,
)
from firetrack.triangulate_uploads import validate_calibration
from firetrack.webui import nomocap_store_rel

import test_calibration_integration as base  # module import keeps pytest from collecting the base class twice

S = SUBPIXELS_PER_PIXEL


def camera_xml(serial, K, dist=(0, 0, 0, 0, 0), size=(1080, 1920), left=0, top=0, *,
               calibrated="true", extra_cameras="", wrap=False, tangential="tangentalDistortion"):
    """QTM calibration XML whose OpenCV conversion is exactly ``K``/``dist``."""
    k1, k2, p1, p2, k3 = dist
    w, h = size
    body = f"""<calibration calibrated="{calibrated}" source="test" created="2026-12-09 10:00:00"
    qtm-version="2024.2" type="regular" wandLength="601.0" maximumFrames="1000">
  <results std-dev="0.2" min-max-diff="0.4"/>
  <cameras>
    <camera active="1" calibrated="True" message="Camera passed" point-count="999" avg-residual="0.3"
            serial="{serial}" model="Miqus Video" viewrotation="0">
      <fov_marker left="0" top="0" right="1919" bottom="1087"/>
      <fov_marker_max left="0" top="0" right="1919" bottom="1087"/>
      <fov_video left="{left}" top="{top}" right="{left + w - 1}" bottom="{top + h - 1}"/>
      <fov_video_max left="0" top="0" right="4095" bottom="4095"/>
      <transform x="1000" y="-2000" z="1500" r11="1" r12="0" r13="0" r21="0" r22="0" r23="-1"
                 r31="0" r32="1" r33="0"/>
      <intrinsic focalLength="4.2" sensorMinU="0" sensorMaxU="{(left + w - 1) * S:g}" sensorMinV="0"
                 sensorMaxV="{(top + h - 1) * S:g}" focalLengthU="{K[0][0] * S:.6f}"
                 focalLengthV="{K[1][1] * S:.6f}" centerPointU="{(K[0][2] + left) * S:.6f}"
                 centerPointV="{(K[1][2] + top) * S:.6f}" skew="{K[0][1] * S:.6f}"
                 radialDistortion1="{k1}" radialDistortion2="{k2}" radialDistortion3="{k3}"
                 {tangential}1="{p1}" {tangential}2="{p2}"/>
    </camera>{extra_cameras}
  </cameras>
</calibration>"""
    if wrap:
        body = f"<QTM_Parameters_Ver_1.28>{body}</QTM_Parameters_Ver_1.28>"
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body


K = np.array([[905., 0, 540], [0, 910, 960], [0, 0, 1]])
DIST = (-0.11, 0.07, 0.001, -0.002, 0.01)


class QtmXmlParsingTests(unittest.TestCase):
    def test_round_trip_to_opencv(self):
        calibration = parse_qtm_calibration(camera_xml("cam1", K, DIST, left=100, top=40))
        camera = calibration.camera()
        self.assertEqual((camera.serial, camera.model), ("cam1", "Miqus Video"))
        self.assertTrue(calibration.calibrated and camera.calibrated and camera.active)
        K_out, dist, size = opencv_intrinsics(camera)
        np.testing.assert_allclose(K_out, K, atol=1e-6)
        np.testing.assert_allclose(dist, DIST)  # OpenCV order k1, k2, p1, p2, k3
        self.assertEqual(size, (1080, 1920))

    def test_wrapper_case_and_spelling_variants(self):
        text = camera_xml("cam1", K, DIST, wrap=True, tangential="tangentialDistortion")
        text = text.replace("focalLengthU", "FOCALLENGTHU").replace("<intrinsic", "<Intrinsic")
        K_out, dist, _ = opencv_intrinsics(parse_qtm_calibration(text).camera())
        np.testing.assert_allclose(K_out, K, atol=1e-6)
        np.testing.assert_allclose(dist, DIST)

    def test_transform_is_parsed_in_metres_row_major(self):
        transform = parse_qtm_calibration(camera_xml("cam1", K)).camera().transform
        np.testing.assert_allclose(transform.position_m, [1.0, -2.0, 1.5])
        np.testing.assert_array_equal(transform.rotation, [[1, 0, 0], [0, 0, -1], [0, 1, 0]])

    def test_multi_camera_file_selects_by_serial(self):
        second = camera_xml("cam2", K * [[2, 1, 1], [1, 2, 1], [1, 1, 1]])
        second = second[second.index("<camera "):second.index("</camera>") + len("</camera>")]
        calibration = parse_qtm_calibration(camera_xml("cam1", K, extra_cameras=second))
        self.assertEqual(calibration.camera("cam2").serial, "cam2")
        with self.assertRaisesRegex(QtmXmlError, "none has serial 'cam9'"):
            calibration.camera("cam9")

    def test_rejects_unusable_documents(self):
        cases = {
            "not well-formed": "<calibration>",
            "Expected a QTM <calibration>": "<General/>",
            "no <cameras>": "<calibration calibrated='true'/>",
            "DTDs": '<!DOCTYPE x [<!ENTITY a "aaaa">]><calibration/>',
            "missing attribute focalLengthU": camera_xml("cam1", K).replace("focalLengthU", "focalLengthX"),
            "not a number": camera_xml("cam1", K).replace('focalLength="4.2"', 'focalLength="abc"'),
        }
        for message, text in cases.items():
            with self.subTest(message), self.assertRaisesRegex(QtmXmlError, message):
                parse_qtm_calibration(text)

    def test_conversion_guards_units(self):
        # Pixels written where QTM sub-pixels are expected put the principal point off-image.
        text = camera_xml("cam1", K).replace(f'centerPointU="{540 * S:.6f}"', f'centerPointU="{540 * S * S:.6f}"')
        with self.assertRaisesRegex(QtmXmlError, "outside the 1080x1920 video"):
            opencv_intrinsics(parse_qtm_calibration(text).camera())
        no_video = camera_xml("cam1", K).replace("<fov_video ", "<fov_other ")
        with self.assertRaisesRegex(QtmXmlError, "fov_video"):
            opencv_intrinsics(parse_qtm_calibration(no_video).camera())

    def test_uncalibrated_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "camera.xml"
            path.write_text(camera_xml("cam1", K, calibrated="false"))
            with self.assertRaisesRegex(QtmXmlError, "calibrated=false"):
                load_qtm_intrinsics(path, "cam1")


class QtmXmlCalibrationTests(base.CalibrationIntegrationTests):
    """Rerun the flight-log calibration tests with intrinsics from camera.xml."""

    def setUp(self):
        super().setUp()
        for name in self.poses:
            folder = self.run / name
            (folder / "camera.json").unlink()
            (folder / "camera.xml").write_text(camera_xml(name, self.K, left=420, top=8))

    def test_missing_inputs_reports_each_camera_and_exact_file(self):
        for name in self.poses:
            (self.run / name / "camera.xml").unlink()
        with self.assertRaises(ValueError) as error:
            load_camera_clips(self.run, self.detections)
        self.assertIn("cam1/camera.json", str(error.exception))
        self.assertIn("cam2/camera.json", str(error.exception))
        self.assertIn("camera.xml", str(error.exception))

    def test_sensor_priors_require_explicit_conventions(self):
        # Priors still live in camera.json; with camera.xml it carries no K.
        (self.run / "cam1" / "camera.json").write_text("{}")
        super().test_sensor_priors_require_explicit_conventions()

    def test_clips_use_xml_intrinsics_without_priors(self):
        clips = load_camera_clips(self.run, self.detections)
        self.assertEqual({clip.intrinsics_source for clip in clips}, {QTM_INTRINSICS})
        np.testing.assert_allclose(clips[0].K_source, self.K, atol=1e-6)
        self.assertEqual(clips[0].source_resolution, (1080, 1920))
        self.assertIsInstance(load_priors(clips[0].folder, {}, 0, 1), Priors)

    def test_xml_and_explicit_json_together_are_ambiguous(self):
        (self.run / "cam1" / "camera.json").write_text(json.dumps({"K": self.K.tolist(), "resolution": [1080, 1920], "dist": [0] * 5}))
        with self.assertRaisesRegex(ValueError, "both camera.xml and an explicit K"):
            load_camera_clips(self.run, self.detections)

    def test_camera_json_without_K_can_still_carry_priors(self):
        (self.run / "cam1" / "camera.json").write_text(json.dumps({"device": {"model": "Pixel"}}))
        clips = {clip.name: clip for clip in load_camera_clips(self.run, self.detections)}
        self.assertEqual(clips["cam1"].intrinsics_source, QTM_INTRINSICS)
        np.testing.assert_array_equal(_image_space_K(clips["cam1"], 1080, 1920), clips["cam1"].K_source)

    def test_calibration_output_is_valid(self):
        self.calibrate()
        cameras = validate_calibration(json.loads(self.output.read_text()))
        self.assertEqual({cam["video"] for cam in cameras}, set(self.poses))


class QtmXmlUploadTests(unittest.TestCase):
    def test_zip_upload_keeps_camera_xml(self):
        self.assertEqual(nomocap_store_rel("run/cam1/camera.xml"), Path("cam1/camera.xml"))


if __name__ == "__main__":
    unittest.main()
