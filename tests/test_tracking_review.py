"""Tracking review resolves and edits only the requested camera output."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from firetrack.dashboard import DASHBOARD_HTML
from firetrack.detect import VideoSpec
from firetrack.results import list_detections, load_centroids
from firetrack.results_page import RESULTS_HTML
from firetrack.webui import WebConfig, _has_detection, serve_webui


class TrackingReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def detection(self, run: str, camera: str) -> Path:
        output = self.root / "detections" / "tracking_uploads" / run / camera
        output.mkdir(parents=True)
        npz = output / "centroids.npz"
        np.savez(npz, centroids=np.array([[10.0, 20.0], [30.0, 40.0]]),
                 frame_indices=np.arange(2), width=1080, height=1920, fps=30.0,
                 video_path=f"/video/{run}/{camera}.mp4")
        (output / "summary.json").write_text(json.dumps({
            "relative_dir": f"tracking_uploads/{run}/{camera}",
            "label": camera, "n_frames": 2, "n_detected": 2,
        }))
        return npz

    def test_review_button_targets_selected_tracking_run(self) -> None:
        page = DASHBOARD_HTML.decode()
        self.assertIn('id="tracking-review-detections"', page)
        self.assertIn("scope=tracking&run='+encodeURIComponent(activeTrackingRun)", page)

    def test_four_camera_run_is_available_in_review(self) -> None:
        for camera in ("cam1", "cam2", "cam3", "cam4"):
            self.detection("run_a", camera)
        rows = [r for r in list_detections(self.root / "detections") if r["run"] == "run_a"]
        self.assertEqual([r["dir"].split("/")[-1] for r in rows], ["cam1", "cam2", "cam3", "cam4"])
        self.assertEqual(load_centroids(self.root / "detections", rows[-1]["dir"])["n_frames"], 2)
        page = RESULTS_HTML.decode()
        self.assertIn("grid.classList.toggle('four-cameras',noMocap&&!reviewMode&&cams.length===4)", page)
        self.assertIn(".nomocap .detgrid.four-cameras{grid-template-columns:repeat(2", page)

    def test_standalone_review_shows_selected_camera_only(self) -> None:
        page = RESULTS_HTML.decode()
        self.assertIn("const reviewMode=noMocap&&resultParams.get('embedded')!=='1'", page)
        self.assertIn(".nomocap.review-mode .runbar{display:none}", page)
        self.assertIn(".nomocap.review-mode .wrap{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr) auto}", page)
        self.assertIn(".nomocap.review-mode #detheading{display:none}", page)
        self.assertIn(".nomocap.review-mode #camera-picker{display:flex}", page)
        self.assertIn("document.getElementById('detedit').appendChild(document.getElementById('camera-picker'))", page)
        self.assertIn(".nomocap.review-mode #play{width:32px;height:28px", page)
        self.assertIn(".nomocap.review-mode .detpane:not(.active){display:none}", page)
        self.assertIn("const visibleCams=reviewMode?[activeCam()].filter(Boolean):det.cams", page)
        self.assertIn("document.getElementById('editbtn').after(document.getElementById('detmeta'))", page)
        self.assertIn("const cams=reviewMode?[activeCam()].filter(Boolean):det.cams", page)
        self.assertIn("if(reviewMode&&changed&&playback.count)", page)

    def test_review_not_ready_without_centroid_file(self) -> None:
        npz = self.detection("run_a", "cam1")
        video = self.root / "tracking_uploads/run_a/cam1/video.mp4"
        video.parent.mkdir(parents=True)
        video.touch()
        spec = VideoSpec("cam1", Path("tracking_uploads/run_a/cam1"), video)
        self.assertTrue(_has_detection(WebConfig(self.root), spec))
        npz.unlink()
        self.assertFalse(_has_detection(WebConfig(self.root), spec))

    def test_save_route_changes_only_requested_camera(self) -> None:
        self.detection("run_a", "cam1")
        self.detection("run_a", "cam2")
        self.detection("run_a", "cam3")
        edited = self.detection("run_a", "cam4")
        other_run = self.detection("run_b", "cam4")
        rows = list_detections(self.root / "detections")
        self.assertEqual({r["dir"] for r in rows if r["run"] == "run_a"}, {
            "tracking_uploads/run_a/cam1", "tracking_uploads/run_a/cam2",
            "tracking_uploads/run_a/cam3", "tracking_uploads/run_a/cam4",
        })

        with patch("firetrack.webui.ThreadingHTTPServer") as server, patch(
            "firetrack.webui.ClassificationService.preload"
        ):
            serve_webui(work_root=self.root, host="127.0.0.1", port=0)
            handler = object.__new__(server.call_args.args[1])
            with patch.object(handler, "_json") as send:
                handler._handle_centroid_edit({
                    "dir": "tracking_uploads/run_a/cam4",
                    "edits": [{"frame": 0, "x": 55.0, "y": 66.0},
                              {"frame": 1, "clear": True}],
                })
                send.assert_called_once_with(200, {"n_frames": 2, "n_detected": 1})

        loaded = load_centroids(self.root / "detections", "tracking_uploads/run_a/cam4")
        self.assertEqual(loaded["centroids"], [[55.0, 66.0], [None, None]])
        self.assertEqual(loaded["n_detected"], 1)
        with np.load(edited, allow_pickle=False) as data:
            self.assertEqual(data["centroids"][0].tolist(), [55.0, 66.0])
            self.assertTrue(np.isnan(data["centroids"][1]).all())
        with np.load(other_run, allow_pickle=False) as data:
            self.assertEqual(data["centroids"][0].tolist(), [10.0, 20.0])
        with np.load(self.root / "detections/tracking_uploads/run_a/cam1/centroids.npz", allow_pickle=False) as data:
            self.assertEqual(data["centroids"][0].tolist(), [10.0, 20.0])
        summary = json.loads(edited.with_name("summary.json").read_text())
        self.assertEqual(summary["n_detected"], 1)

    def test_save_rejected_while_pipeline_job_is_running(self) -> None:
        npz = self.detection("run_a", "cam1")
        with patch("firetrack.webui.ThreadingHTTPServer") as server, patch(
            "firetrack.webui.ClassificationService.preload"
        ), patch("firetrack.webui.JobRunner") as runner_type:
            runner_type.return_value.is_running = True
            serve_webui(work_root=self.root, host="127.0.0.1", port=0)
            handler = object.__new__(server.call_args.args[1])
            with patch.object(handler, "_json") as send:
                handler._handle_centroid_edit({
                    "dir": "tracking_uploads/run_a/cam1",
                    "edits": [{"frame": 0, "clear": True}],
                })
                self.assertEqual(send.call_args.args[0], 409)
        with np.load(npz, allow_pickle=False) as data:
            self.assertEqual(data["centroids"][0].tolist(), [10.0, 20.0])


if __name__ == "__main__":
    unittest.main()
