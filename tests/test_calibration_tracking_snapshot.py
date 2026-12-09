import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from firetrack.webui import WebConfig, _tracking_runs, clear_calibration, serve_webui, snapshot_calibration_as_tracking


class CalibrationTrackingSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg = WebConfig(Path(self.temp.name) / "work")
        self.cfg.work_root.mkdir()
        cameras = []
        for label in ("cam1", "cam2"):
            video = self.cfg.uploads_root / label / "video.mp4"
            video.parent.mkdir(parents=True)
            video.write_bytes(f"{label} video".encode())
            (video.parent / "metadata.json").write_text('{"startTime":1790000000000000}')
            detection = self.cfg.detections_root / "uploads" / label
            detection.mkdir(parents=True)
            np.savez(detection / "centroids.npz", centroids=np.array([[1.0, 2.0]]),
                     video_path=str(video), relative_dir=f"uploads/{label}", label=label,
                     fps=30.0, width=1080, height=1920)
            (detection / "summary.json").write_text(json.dumps({
                "video_path": str(video), "relative_dir": f"uploads/{label}",
                "centroids_path": str(detection / "centroids.npz"), "masks_path": None,
            }))
            cameras.append({"video": label, "K": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                            "R": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "t": [0, 0, 0]})
        self.cfg.uploads_calibration_json.write_text(json.dumps({"cameras": cameras}))
        self.cfg.uploads_clicks_json.write_text(json.dumps([{
            "label": "cam1", "run": "uploads", "video_path": str(self.cfg.uploads_root / "cam1" / "video.mp4"),
            "click_x": 1.0, "click_y": 2.0, "click_frame": 0, "approved": True,
        }]))

    def test_snapshot_rewrites_paths_and_survives_calibration_clear(self):
        with patch("firetrack.webui.probe", return_value=(1, 1080, 1920)):
            run = snapshot_calibration_as_tracking(self.cfg)
        self.assertEqual(run, "calibration_check")
        self.assertEqual(_tracking_runs(self.cfg), [run])
        target = self.cfg.tracking_run_root(run)
        detection = self.cfg.detections_root / "tracking_uploads" / run / "cam1"
        self.assertEqual((target / "cam1" / "video.mp4").read_bytes(), b"cam1 video")
        self.assertEqual(json.loads((target / "manifest.json").read_text())[0]["video_path"],
                         str(target / "cam1" / "video.mp4"))
        with np.load(detection / "centroids.npz", allow_pickle=False) as data:
            self.assertEqual(str(data["video_path"]), str(target / "cam1" / "video.mp4"))
            self.assertEqual(str(data["relative_dir"]), f"tracking_uploads/{run}/cam1")
            self.assertEqual(data["centroids"][0].tolist(), [1.0, 2.0])
        summary = json.loads((detection / "summary.json").read_text())
        self.assertEqual(summary["centroids_path"], str(detection / "centroids.npz"))
        clicks = json.loads(self.cfg.tracking_run_clicks_json(run).read_text())
        self.assertEqual(clicks[0]["video_path"], str(target / "cam1" / "video.mp4"))
        clear_calibration(self.cfg)
        self.assertTrue((target / "cam1" / "video.mp4").is_file())
        self.assertTrue((detection / "centroids.npz").is_file())
        self.assertTrue(self.cfg.tracking_run_clicks_json(run).is_file())

    def test_snapshot_is_idempotent_and_never_overwrites_other_tracking_run(self):
        other = self.cfg.tracking_run_root("calibration_check")
        other.mkdir(parents=True)
        (other / "keep.txt").write_text("existing")
        with patch("firetrack.webui.probe", return_value=(1, 1080, 1920)):
            first = snapshot_calibration_as_tracking(self.cfg)
            second = snapshot_calibration_as_tracking(self.cfg)
        self.assertEqual(first, "calibration_check_2")
        self.assertEqual(second, first)
        self.assertEqual((other / "keep.txt").read_text(), "existing")

    def test_missing_detection_does_not_create_run(self):
        (self.cfg.detections_root / "uploads" / "cam2" / "centroids.npz").unlink()
        with self.assertRaisesRegex(ValueError, "Detect every"):
            snapshot_calibration_as_tracking(self.cfg)
        self.assertFalse(self.cfg.tracking_uploads_root.exists())

    def test_manual_endpoint_reuses_completed_calibration(self):
        with patch("firetrack.webui.ThreadingHTTPServer") as server, \
                patch("firetrack.webui.JobRunner") as runner, \
                patch("firetrack.webui.ClassificationService"):
            runner.return_value.start.return_value = True
            serve_webui(work_root=self.cfg.work_root, host="127.0.0.1", port=0)
            handler = object.__new__(server.call_args.args[1])
            with patch.object(handler, "_json") as response:
                handler._handle_calibration_use_as_tracking()
            self.assertEqual(response.call_args.args[0], 202)
            self.assertEqual(runner.return_value.start.call_args.args[0], "upload:use-as-tracking")
            with patch("firetrack.webui.probe", return_value=(1, 1080, 1920)):
                runner.return_value.start.call_args.args[1]()
            self.assertIn("calibration_check", _tracking_runs(self.cfg))


if __name__ == "__main__":
    unittest.main()
