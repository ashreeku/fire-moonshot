"""Portable detection downloads preserve pixel and frame-time semantics."""
from __future__ import annotations

import csv
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

from firetrack.detection_export import build_detection_zip
from firetrack.webui import serve_webui


class DetectionExportTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.clips = Path(temp.name) / "clips"
        self.detections = Path(temp.name) / "detections"

    def camera(self, name: str, *, detected: bool = True, wrong_video: bool = False) -> None:
        clip = self.clips / name
        output = self.detections / name
        clip.mkdir(parents=True)
        output.mkdir(parents=True)
        (clip / "video.mp4").touch()
        (clip / "metadata.json").write_text(json.dumps({"startTime": 1_000_000_000}))
        (clip / "camera.json").write_text('{"intrinsics":"supplied"}')
        if detected:
            np.savez(output / "centroids.npz",
                     centroids=np.array([[12.5, 40.0], [np.nan, np.nan]]),
                     frame_indices=np.arange(2), width=1080, height=1920, fps=2.0,
                     video_path=str(clip / ("other.mp4" if wrong_video else "video.mp4")))
            (output / "summary.json").write_text('{"n_frames":2}')

    def test_exports_only_completed_cameras_with_frame_times(self) -> None:
        self.camera("cam1")
        self.camera("cam2", detected=False)

        with ZipFile(BytesIO(build_detection_zip(self.clips, self.detections))) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(set(archive.namelist()), {
                "README.txt", "cam1/centroids.csv", "cam1/centroids.npz",
                "cam1/summary.json", "cam1/metadata.json", "cam1/camera.json",
            })
            rows = list(csv.DictReader(StringIO(archive.read("cam1/centroids.csv").decode())))
            self.assertEqual(rows[0], {
                "frame_index": "0", "epoch_time_s": "1000.000000000",
                "x_px": "12.500000", "y_px": "40.000000", "detected": "1",
            })
            self.assertEqual(rows[1], {
                "frame_index": "1", "epoch_time_s": "1000.500000000",
                "x_px": "", "y_px": "", "detected": "0",
            })
            with np.load(BytesIO(archive.read("cam1/centroids.npz")), allow_pickle=False) as data:
                self.assertEqual(data["centroids"].shape, (2, 2))

    def test_rejects_detections_for_another_video(self) -> None:
        self.camera("cam1", wrong_video=True)
        with self.assertRaisesRegex(ValueError, "different video"):
            build_detection_zip(self.clips, self.detections)

    def test_no_completed_cameras(self) -> None:
        self.camera("cam1", detected=False)
        with self.assertRaises(FileNotFoundError):
            build_detection_zip(self.clips, self.detections)

    def test_download_route_uses_requested_tracking_run(self) -> None:
        root = self.clips.parent
        self.clips = root / "tracking_uploads" / "run_a"
        self.detections = root / "detections" / "tracking_uploads" / "run_a"
        self.camera("cam1")
        with patch("firetrack.webui.ThreadingHTTPServer") as server, patch(
            "firetrack.webui.ClassificationService.preload"
        ):
            serve_webui(work_root=root, host="127.0.0.1", port=0)
            handler = object.__new__(server.call_args.args[1])
            handler.wfile = BytesIO()
            with patch.object(handler, "send_response") as response, patch.object(
                handler, "end_headers"
            ), patch.object(handler, "send_header") as header:
                handler._serve_detection_download({"bucket": ["tracking"], "run": ["run_a"]})
                response.assert_called_with(200)
                header.assert_any_call("Content-Disposition", 'attachment; filename="run_a_detections.zip"')
            with ZipFile(BytesIO(handler.wfile.getvalue())) as archive:
                self.assertIn("cam1/centroids.csv", archive.namelist())

            handler.wfile = BytesIO()
            with patch.object(handler, "send_response") as response, patch.object(
                handler, "end_headers"
            ), patch.object(handler, "send_header"):
                handler._serve_detection_download({"bucket": ["tracking"], "run": ["run_b"]})
                response.assert_called_with(404)


if __name__ == "__main__":
    unittest.main()
