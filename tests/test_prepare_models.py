"""Exercise real offline Hub cache resolution without downloading model weights."""
import builtins
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from huggingface_hub import constants
from huggingface_hub.errors import GatedRepoError

from firetrack import classify

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "prepare_models.py"
spec = importlib.util.spec_from_file_location("prepare_models_script", SCRIPT_PATH)
prepare_models = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare_models)


class OfflineModelsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = Path(self.temp.name)
        self.sam3_revision = "a" * 40
        self.classifier_revision = "b" * 40
        self.classifier_manifest = {
            "repo_id": "test/classifier", "filename": "classifier.pt",
            "revision": self.classifier_revision,
            "sha256": hashlib.sha256(b"classifier bundle").hexdigest(),
        }
        self.sam3_config = self.cache_file("facebook/sam3", self.sam3_revision, "config.json", b"{}", main=True)
        self.sam3_checkpoint = self.cache_file("facebook/sam3", self.sam3_revision, "sam3.pt", b"sam3 weights")
        self.classifier_checkpoint = self.cache_file(
            "test/classifier", self.classifier_revision, "classifier.pt", b"classifier bundle",
        )
        patches = [
            patch.object(constants, "HF_HUB_CACHE", str(self.cache)),
            patch.object(classify, "load_model_manifest", return_value=self.classifier_manifest),
            patch("requests.sessions.Session.request", side_effect=AssertionError("Offline HTTP request")),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def cache_file(self, repo_id, revision, filename, content, *, main=False):
        repo = self.cache / ("models--" + repo_id.replace("/", "--"))
        blob = repo / "blobs" / hashlib.sha256(content).hexdigest()
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(content)
        snapshot = repo / "snapshots" / revision / filename
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.symlink_to(Path("../../blobs") / blob.name)
        if main:
            (repo / "refs").mkdir(exist_ok=True)
            (repo / "refs" / "main").write_text(revision)
        return snapshot

    def test_both_models_resolve_offline_without_importing_gpu_models(self):
        original_import = builtins.__import__

        def import_without_models(name, *args, **kwargs):
            if name.split(".")[0] in ("sam3", "torch"):
                raise AssertionError(f"Prefetch must not import {name}")
            return original_import(name, *args, **kwargs)

        stdout = io.StringIO()
        with patch("builtins.__import__", side_effect=import_without_models), redirect_stdout(stdout):
            self.assertEqual(prepare_models.main(["--sam3", "--classifier", "--offline"]), 0)
        paths = json.loads(stdout.getvalue())
        self.assertEqual(Path(paths["sam3"]), self.sam3_checkpoint)
        self.assertEqual(Path(paths["classifier"]), self.classifier_checkpoint)
        self.assertEqual(Path(paths["sam3"]).read_bytes(), b"sam3 weights")

    def test_incomplete_sam3_cache_requires_prefetch(self):
        main_ref = self.cache / "models--facebook--sam3" / "refs" / "main"
        for missing in (self.sam3_config, self.sam3_checkpoint, main_ref):
            with self.subTest(missing=missing.name):
                backup = missing.with_name(missing.name + ".backup")
                missing.rename(backup)
                try:
                    with self.assertRaisesRegex(RuntimeError, "prepare_models.py --sam3.*same HF_HOME"):
                        prepare_models.download_sam3_model(local_files_only=True)
                finally:
                    backup.rename(missing)

    def test_classifier_only_does_not_require_sam3(self):
        self.sam3_checkpoint.unlink()
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(prepare_models.main(["--classifier", "--offline-available"]), 0)
        paths = json.loads(stdout.getvalue())
        self.assertEqual(set(paths), {"classifier"})
        self.assertEqual(Path(paths["classifier"]), self.classifier_checkpoint)

    def test_sam3_only_does_not_require_classifier(self):
        self.classifier_checkpoint.unlink()
        stdout = io.StringIO()
        with patch.object(classify, "load_model_manifest", side_effect=AssertionError("Unselected classifier")), \
                redirect_stdout(stdout):
            self.assertEqual(prepare_models.main(["--sam3", "--offline-available"]), 0)
        paths = json.loads(stdout.getvalue())
        self.assertEqual(set(paths), {"sam3"})
        self.assertEqual(Path(paths["sam3"]), self.sam3_checkpoint)

    def test_no_selection_exits_before_any_download(self):
        stderr = io.StringIO()
        with patch("huggingface_hub.hf_hub_download") as download, redirect_stderr(stderr), \
                self.assertRaises(SystemExit) as error:
            prepare_models.main([])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("select at least one model", stderr.getvalue())
        download.assert_not_called()

    def test_gated_sam3_repo_explains_access_requirement(self):
        with patch("huggingface_hub.hf_hub_download", side_effect=GatedRepoError("403")), \
                self.assertRaisesRegex(RuntimeError, "huggingface.co/facebook/sam3.*approved account"):
            prepare_models.download_sam3_model()


if __name__ == "__main__":
    unittest.main()
