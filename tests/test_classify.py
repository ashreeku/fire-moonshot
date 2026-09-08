"""Classifier integration contracts; no network or neural network is required."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from huggingface_hub.errors import LocalEntryNotFoundError

from firetrack import classify


class ModelCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "weights.pt"
        self.path.write_bytes(b"inference bundle")
        self.manifest = {
            "repo_id": "test/classifier", "filename": "weights.pt",
            "revision": "a" * 40,
            "sha256": hashlib.sha256(self.path.read_bytes()).hexdigest(),
        }

    def test_download_pins_revision_and_uses_default_shared_cache(self):
        with patch.object(classify, "load_model_manifest", return_value=self.manifest), \
                patch("huggingface_hub.hf_hub_download", return_value=str(self.path)) as download:
            self.assertEqual(classify.download_classifier_model(), self.path)
        download.assert_called_once_with(
            repo_id="test/classifier", filename="weights.pt",
            revision="a" * 40, local_files_only=False,
        )

    def test_offline_requests_only_cached_weights(self):
        with patch.object(classify, "load_model_manifest", return_value=self.manifest), \
                patch("huggingface_hub.hf_hub_download", return_value=str(self.path)) as download:
            classify.download_classifier_model(local_files_only=True)
        self.assertTrue(download.call_args.kwargs["local_files_only"])

    def test_tampered_weights_are_rejected(self):
        self.path.write_bytes(b"changed model")
        with patch.object(classify, "load_model_manifest", return_value=self.manifest), \
                patch("huggingface_hub.hf_hub_download", return_value=str(self.path)), \
                self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            classify.download_classifier_model()

    def test_missing_offline_cache_explains_how_to_prefetch(self):
        with patch.object(classify, "load_model_manifest", return_value=self.manifest), \
                patch("huggingface_hub.hf_hub_download", side_effect=LocalEntryNotFoundError("missing")), \
                self.assertRaisesRegex(RuntimeError, "prepare_models.py --classifier.*same HF_HOME"):
            classify.download_classifier_model(local_files_only=True)

    def test_manifest_rejects_a_moving_revision(self):
        manifest_path = Path(self.temp.name) / "fire-moonshot-classifier-model.json"
        manifest_path.write_text(json.dumps({**self.manifest, "revision": "main"}))
        with patch.object(classify.resources, "files", return_value=manifest_path.parent), \
                self.assertRaisesRegex(ValueError, "full Hugging Face commit"):
            classify.load_model_manifest()


class ClassificationTests(unittest.TestCase):
    def test_passes_full_input_to_predictor_and_saves_result(self):
        with tempfile.TemporaryDirectory() as temp:
            trajectory = Path(temp) / "trajectory.npz"
            trajectory.touch()
            output = Path(temp) / "classification" / "prediction.json"
            with patch.object(classify, "build_classifier_predictor") as build:
                predictor = build.return_value
                predictor.predict_trajectory.return_value = {"prediction": "PX4", "n_windows": 7}
                result = classify.classify_trajectory(
                    trajectory, output_path=output, local_files_only=True,
                    measurement_type="vision", device="cpu", batch_size=32,
                )
            build.assert_called_once_with(device="cpu", batch_size=32, local_files_only=True)
            predictor.predict_trajectory.assert_called_once_with(trajectory, measurement_type="vision")
            self.assertEqual(json.loads(output.read_text()), result)

    def test_missing_input_fails_before_loading_model(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(classify, "build_classifier_predictor") as build, \
                self.assertRaises(FileNotFoundError):
            classify.classify_trajectory(Path(temp) / "missing.csv")
        build.assert_not_called()


class CliTests(unittest.TestCase):
    def test_model_preparation_is_not_a_firetrack_command(self):
        from firetrack.cli import main

        for command in ("classifier-model", "prepare-models"):
            with self.subTest(command=command), redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as error:
                main([command])
            self.assertEqual(error.exception.code, 2)

    def test_classify_command_forwards_input_and_output(self):
        from firetrack.cli import main

        stdout = io.StringIO()
        with patch.object(classify, "classify_trajectory", return_value={"prediction": "Unknown"}) as predict, \
                redirect_stdout(stdout):
            self.assertEqual(main([
                "classify", "--trajectory", "trajectory.csv", "--output", "prediction.json", "--offline",
            ]), 0)
        predict.assert_called_once_with(
            Path("trajectory.csv"), output_path=Path("prediction.json"),
            measurement_type="vision", device="cpu", batch_size=128, local_files_only=True,
        )
        self.assertEqual(json.loads(stdout.getvalue()), {"prediction": "Unknown"})


if __name__ == "__main__":
    unittest.main()
