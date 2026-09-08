"""Load the pinned classifier from the shared Hugging Face cache."""
from __future__ import annotations

import hashlib
from importlib import resources
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fire_moonshot_classifier.inference import TrajectoryPredictor


def load_model_manifest() -> dict[str, str]:
    """Read packaged metadata, including when FireTrack is installed as a wheel."""
    manifest = json.loads(
        resources.files("vendor.moonshot_classifier_assets")
        .joinpath("fire-moonshot-classifier-model.json")
        .read_text(encoding="utf-8")
    )
    required = ("repo_id", "filename", "revision", "sha256")
    if not isinstance(manifest, dict) or any(
        not isinstance(manifest.get(key), str) or not manifest[key] for key in required
    ):
        raise ValueError(f"Classifier model manifest requires: {', '.join(required)}")
    if not re.fullmatch(r"[0-9a-f]{40}", manifest["revision"]):
        raise ValueError("Classifier model revision must be a full Hugging Face commit SHA")
    if not re.fullmatch(r"[0-9a-f]{64}", manifest["sha256"]):
        raise ValueError("Classifier model sha256 must be a 64-character SHA256 digest")
    return manifest


def _download_model(manifest: dict[str, str], *, local_files_only: bool) -> Path:
    # Lazy imports keep the CLI and model prefetch independent of PyTorch/SAM3.
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        model_path = Path(hf_hub_download(
            repo_id=manifest["repo_id"],
            filename=manifest["filename"],
            revision=manifest["revision"],
            local_files_only=local_files_only,
        ))
    except LocalEntryNotFoundError as exc:
        raise RuntimeError(
            "The pinned classifier model is unavailable in the Hugging Face cache. "
            "Run 'python scripts/prepare_models.py --classifier' from the FireTrack repo "
            "while online with the same HF_HOME "
            "before using offline mode."
        ) from exc

    digest = hashlib.sha256()
    with model_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != manifest["sha256"]:
        raise ValueError(f"Classifier model SHA256 mismatch: {model_path}")
    return model_path


def download_classifier_model(*, local_files_only: bool = False) -> Path:
    """Download/verify weights without loading the network; honor HF_HOME/offline mode."""
    return _download_model(load_model_manifest(), local_files_only=local_files_only)


def build_classifier_predictor(
    *, device: str = "cpu", batch_size: int = 128, local_files_only: bool = False,
) -> TrajectoryPredictor:
    """Create a predictor to reuse across trajectories within one worker."""
    manifest = load_model_manifest()
    model_path = _download_model(manifest, local_files_only=local_files_only)
    from fire_moonshot_classifier.inference import TrajectoryPredictor

    return TrajectoryPredictor(
        model_path, device=device, batch_size=batch_size,
        expected_sha256=manifest["sha256"],
    )


def classify_trajectory(
    trajectory_path: str | Path,
    *, output_path: str | Path | None = None,
    measurement_type: str = "vision",
    device: str = "cpu",
    batch_size: int = 128,
    local_files_only: bool = False,
) -> dict:
    """Classify the full CSV/NPZ and optionally save its JSON result."""
    trajectory_path = Path(trajectory_path).expanduser()
    if not trajectory_path.is_file():
        raise FileNotFoundError(f"Trajectory file not found: {trajectory_path}")
    predictor = build_classifier_predictor(
        device=device, batch_size=batch_size, local_files_only=local_files_only,
    )
    result = predictor.predict_trajectory(trajectory_path, measurement_type=measurement_type)
    if output_path is not None:
        output_path = Path(output_path).expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result
