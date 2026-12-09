"""Portable, run-scoped exports of per-frame camera detections."""
from __future__ import annotations

import csv
from io import BytesIO, StringIO
import json
import math
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np


def build_detection_zip(clips_root: Path, detections_root: Path) -> bytes:
    """Bundle completed cameras with original arrays and timestamped CSVs."""
    output = BytesIO()
    included = 0
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for clip_dir in sorted(clips_root.iterdir()) if clips_root.exists() else ():
            if not clip_dir.is_dir():
                continue
            detected_dir = detections_root / clip_dir.name
            npz_path = detected_dir / "centroids.npz"
            summary_path = detected_dir / "summary.json"
            if not npz_path.is_file() or not summary_path.is_file():
                continue
            metadata_path = clip_dir / "metadata.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            start_us = int(metadata["startTime"])
            with np.load(npz_path, allow_pickle=False) as data:
                centroids = np.asarray(data["centroids"], dtype=float)
                frame_indices = np.asarray(data["frame_indices"], dtype=int)
                fps = float(data["fps"])
                video_path = Path(str(data["video_path"])).resolve()
            if video_path != (clip_dir / "video.mp4").resolve():
                raise ValueError(f"{clip_dir.name}: detections refer to a different video")
            if (centroids.ndim != 2 or centroids.shape[1] != 2
                    or not np.array_equal(frame_indices, np.arange(len(centroids)))
                    or not math.isfinite(fps) or fps <= 0):
                raise ValueError(f"{clip_dir.name}: invalid detection arrays or FPS")
            csv_buffer = StringIO(newline="")
            writer = csv.writer(csv_buffer)
            writer.writerow(("frame_index", "epoch_time_s", "x_px", "y_px", "detected"))
            for frame, (x, y) in enumerate(centroids):
                valid = bool(np.isfinite((x, y)).all())
                writer.writerow((frame, f"{start_us * 1e-6 + frame / fps:.9f}",
                                 f"{x:.6f}" if valid else "",
                                 f"{y:.6f}" if valid else "", int(valid)))
            prefix = clip_dir.name + "/"
            archive.writestr(prefix + "centroids.csv", csv_buffer.getvalue())
            archive.write(npz_path, prefix + "centroids.npz")
            archive.write(summary_path, prefix + "summary.json")
            archive.write(metadata_path, prefix + "metadata.json")
            for name in ("camera.json", "camera.xml"):
                camera_path = clip_dir / name
                if camera_path.is_file():
                    archive.write(camera_path, prefix + name)
            included += 1
        if not included:
            raise FileNotFoundError("No completed camera detections to download")
        archive.writestr("README.txt", (
            "Each camera folder contains SAM3 centroid detections in original video pixels.\n"
            "centroids.csv has one row per frame; missing detections have blank x/y and detected=0.\n"
            "epoch_time_s = metadata.json startTime (Unix microseconds) / 1e6 + frame_index / fps.\n"
            "Times are nominal frame times; no interpolation or camera/log offset is applied.\n"
            "centroids.npz is the original app output. camera.json and camera.xml are copied as supplied and are not revalidated.\n"
            "This archive includes completed cameras only; it does not include videos or flight logs.\n"
        ))
    return output.getvalue()
