"""Classification prerequisites, source isolation, persistence, and HTTP guards."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from firetrack import classification, webui


class DashboardClassificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = webui.WebConfig(Path(temp.name))
        self.service = classification.ClassificationService(
            self.cfg.triangulation_root, self.cfg.classification_root,
        )
        self.sha = classification.load_model_manifest()["sha256"]
        availability = patch.object(classification, "classifier_availability", return_value={
            "ready": True, "reason": "cached", "sha256": self.sha,
        })
        self.availability = availability.start()
        self.addCleanup(availability.stop)
        self.prediction = {
            "prediction": "PX4", "reason": "classified", "model_sha256": self.sha,
            "n_windows": 3, "n_accepted": 2, "vote_fraction": 1.0,
        }

    def trajectory(self, rel="uploads", *, times=None, xyz=None, complete=True):
        directory = self.cfg.triangulation_root / rel
        directory.mkdir(parents=True, exist_ok=True)
        times = np.arange(12, dtype=float) if times is None else times
        xyz = np.ones((len(times), 3)) if xyz is None else xyz
        path = directory / "trajectory.npz"
        np.savez(path, times_s=times, trajectory_smooth=xyz)
        if complete:
            (directory / "summary.json").write_text(json.dumps({"n_raw_triangulated": len(times)}))
        return path

    def test_no_trajectory_or_wrong_source_cannot_run(self):
        self.assertFalse(self.service.status("upload")["ready"])
        self.trajectory("run_001")
        self.assertFalse(self.service.status("upload")["ready"])
        self.assertTrue(self.service.status("dataset")["ready"])
        with self.assertRaises(ValueError):
            self.service.status("invalid")

    def test_completion_and_valid_distinct_samples_are_required(self):
        for name, kwargs in [
            ("incomplete", {"complete": False}),
            ("short", {"times": np.arange(9)}),
            ("duplicates", {"times": np.zeros(12)}),
            ("nonfinite", {"xyz": np.full((12, 3), np.nan)}),
            ("bad_shape", {"xyz": np.ones((12, 2))}),
        ]:
            with self.subTest(name=name):
                self.trajectory(name, **kwargs)
                state = self.service.trajectory_status(name)
                self.assertFalse(state["ready"])
                self.assertIsNone(state["result"])
        self.trajectory("valid", times=np.arange(10))
        self.assertTrue(self.service.trajectory_status("valid")["ready"])
        self.assertEqual(self.service.status("dataset")["n_ready"], 1)

    def test_corrupt_trajectory_does_not_break_status(self):
        self.trajectory().write_bytes(b"broken zip")
        self.assertFalse(self.service.status("upload")["ready"])

    def test_missing_cache_blocks_worker_before_loading_model(self):
        self.trajectory()
        self.availability.return_value = {"ready": False, "reason": "Cache the classifier first."}
        with patch.object(classification, "build_classifier_predictor") as build:
            with self.assertRaisesRegex(ValueError, "Cache the classifier"):
                self.service.run("upload")
        build.assert_not_called()

    def test_full_npz_input_reuses_model_and_persists_unknown(self):
        path = self.trajectory()
        self.trajectory("dataset_run")
        predictor = Mock()
        predictor.predict_trajectory.return_value = {
            **self.prediction, "prediction": "Unknown", "reason": "no_turn_segments",
            "n_accepted": 0, "vote_fraction": None,
        }
        progress = Mock()
        with patch.object(classification, "build_classifier_predictor", return_value=predictor) as build:
            self.service.run("upload", progress)
            self.service.run("upload")
        build.assert_called_once_with(device="cpu", local_files_only=True)
        predictor.predict_trajectory.assert_called_with(path, measurement_type="vision")
        self.assertEqual(predictor.predict_trajectory.call_count, 2)
        progress.assert_called_with({"label": "uploads", "frame": 1, "total": 1})
        saved = json.loads((self.cfg.classification_root / "uploads/prediction.json").read_text())
        self.assertEqual(saved["prediction"], "Unknown")
        self.assertEqual(saved["reason"], "no_turn_segments")
        self.assertFalse((self.cfg.classification_root / "dataset_run").exists())
        restarted = classification.ClassificationService(self.cfg.triangulation_root, self.cfg.classification_root)
        self.assertEqual(restarted.status("upload")["n_classified"], 1)
        self.trajectory(xyz=np.full((12, 3), 2.0))
        self.assertEqual(restarted.status("upload")["n_classified"], 0)

    def test_one_failure_keeps_other_results_and_marks_job_failed(self):
        self.trajectory("a")
        self.trajectory("b")
        self.service._predictor = Mock()
        self.service._predictor.predict_trajectory.side_effect = [ValueError("bad input"), self.prediction]
        with self.assertRaisesRegex(RuntimeError, "failed for: a"):
            self.service.run("dataset")
        self.assertIsNotNone(self.service.trajectory_status("b")["result"])
        self.assertEqual(self.service.status("dataset")["n_classified"], 1)

    def test_changed_input_during_inference_is_not_published(self):
        self.trajectory()
        def predict(*args, **kwargs):
            self.trajectory(xyz=np.full((12, 3), 3.0))
            return self.prediction
        self.service._predictor = Mock()
        self.service._predictor.predict_trajectory.side_effect = predict
        with self.assertRaises(RuntimeError):
            self.service.run("upload")
        self.assertIsNone(self.service.trajectory_status("uploads")["result"])

    def handler(self, runner):
        with patch.object(webui, "ThreadingHTTPServer") as server, \
                patch.object(webui, "JobRunner", return_value=runner), \
                patch.object(webui, "ClassificationService", return_value=self.service), \
                redirect_stdout(io.StringIO()):
            webui.serve_webui(work_root=self.cfg.work_root, host="127.0.0.1", port=0)
        handler_type = server.call_args.args[1]
        handler = object.__new__(handler_type)
        handler._json = Mock()
        return handler

    def test_http_rechecks_conditions_even_when_called_without_button(self):
        runner = Mock(is_running=False)
        handler = self.handler(runner)
        handler._handle_run({"stage": "classify", "source": "upload"})
        self.assertEqual(handler._json.call_args.args[0], 400)
        runner.start.assert_not_called()
        self.trajectory()
        handler._handle_run({"stage": "classify", "source": "dataset"})
        self.assertEqual(handler._json.call_args.args[0], 400)
        handler._handle_run({"stage": "classify", "source": "upload"})
        self.assertEqual(handler._json.call_args.args[0], 202)
        self.assertEqual(runner.start.call_args.args[0], "upload:classify")
        self.service.run = Mock()
        runner.start.call_args.args[1]()
        self.service.run.assert_called_once_with("upload", runner.set_progress)
        runner.start.reset_mock()
        runner.is_running = True
        handler._handle_run({"stage": "classify", "source": "upload"})
        self.assertEqual(handler._json.call_args.args[0], 409)
        runner.start.assert_not_called()


class CacheAvailabilityTests(unittest.TestCase):
    def test_cache_check_uses_pinned_revision_without_loading_model(self):
        manifest = classification.load_model_manifest()
        with patch.object(classification, "find_spec", return_value=object()), \
                patch("huggingface_hub.try_to_load_from_cache", return_value=None) as cached, \
                patch.object(classification, "build_classifier_predictor") as build:
            self.assertFalse(classification.classifier_availability()["ready"])
        cached.assert_called_once_with(manifest["repo_id"], manifest["filename"], revision=manifest["revision"])
        build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
