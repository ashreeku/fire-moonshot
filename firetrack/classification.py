"""Dashboard classification of completed, full-resolution 3D trajectories."""
from __future__ import annotations

from functools import lru_cache
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import zipfile

import numpy as np

from .classify import build_classifier_predictor, load_model_manifest
from .results import list_trajectories, trajectory_file, _safe_subdir

# Matches the pinned classifier's minimum before computing velocity.
MIN_VALID_SAMPLES = 10


def classifier_availability() -> dict:
    """Check the pinned cache entry without importing torch or downloading."""
    if find_spec("fire_moonshot_classifier") is None:
        return {"ready": False, "reason": "Classifier package is missing; rebuild the FireTrack image."}
    from huggingface_hub import try_to_load_from_cache

    manifest = load_model_manifest()
    cached = try_to_load_from_cache(
        manifest["repo_id"], manifest["filename"], revision=manifest["revision"],
    )
    ready = isinstance(cached, str) and Path(cached).is_file()
    return {
        "ready": ready,
        "reason": "Classifier model cached (CPU inference)." if ready else
        "Cache the classifier first: python /app/scripts/prepare_models.py --classifier (same HF_HOME).",
        "sha256": manifest["sha256"],
    }


@lru_cache(maxsize=128)
def _inspect_trajectory(path: str, mtime_ns: int, size: int) -> dict:
    """Cache input checks by file version so status polling stays inexpensive."""
    try:
        with np.load(path, allow_pickle=False) as data:
            times = np.asarray(data["times_s"], dtype=float)
            xyz = np.asarray(data["trajectory_smooth"], dtype=float)
        if times.ndim != 1 or xyz.shape != (len(times), 3):
            raise ValueError("Expected times_s (N,) and trajectory_smooth (N, 3).")
        valid = np.isfinite(times) & np.isfinite(xyz).all(axis=1)
        count = len(np.unique(times[valid]))
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        return {
            "ready": count >= MIN_VALID_SAMPLES, "n_valid_samples": count,
            "sha256": digest,
            "reason": "Ready" if count >= MIN_VALID_SAMPLES else
            f"Need at least {MIN_VALID_SAMPLES} finite samples with distinct timestamps; found {count}.",
        }
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile) as exc:
        return {"ready": False, "reason": f"Invalid trajectory: {exc}"}


class ClassificationService:
    def __init__(self, triangulation_root: Path, output_root: Path) -> None:
        self.triangulation_root = triangulation_root
        self.output_root = output_root
        self._predictor = None

    def trajectory_status(self, rel: str) -> dict:
        path = trajectory_file(self.triangulation_root, rel, "npz")
        stat = path.stat()
        state = dict(_inspect_trajectory(str(path), stat.st_mtime_ns, stat.st_size))
        try:
            summary_path = path.parent / "summary.json"
            summary = json.loads(summary_path.read_text())
            if (not isinstance(summary, dict) or summary.get("error") or
                    summary.get("n_raw_triangulated", 0) <= 0 or
                    summary_path.stat().st_mtime_ns < stat.st_mtime_ns):
                raise ValueError("incomplete triangulation")
        except (OSError, ValueError, TypeError):
            state.update(ready=False, reason="Complete triangulation with valid 3D points first.")
        state["result"] = None
        if state["ready"]:
            try:
                result = json.loads(self._output_path(rel).read_text())
                if (isinstance(result, dict) and
                        result.get("trajectory_sha256") == state["sha256"] and
                        result.get("model_sha256") == load_model_manifest()["sha256"]):
                    state["result"] = result
            except (OSError, ValueError):
                pass
        return state

    def _output_path(self, rel: str) -> Path:
        return _safe_subdir(self.output_root, rel) / "prediction.json"

    def status(self, source: str) -> dict:
        if source not in {"upload", "dataset"}:
            raise ValueError("source must be upload or dataset")
        model = classifier_availability()
        rows = []
        for row in list_trajectories(self.triangulation_root):
            if row["source"] != source:
                continue
            try:
                rows.append({**row, **self.trajectory_status(row["dir"])})
            except (OSError, ValueError):
                rows.append({**row, "ready": False, "reason": "Trajectory unavailable.", "result": None})
        n_ready = sum(row["ready"] for row in rows)
        reason = (model["reason"] if not model["ready"] else
                  "Complete triangulation with at least 10 finite, distinct-time samples first."
                  if not n_ready else f"Ready to classify {n_ready} trajectory(s) in this mode on CPU.")
        return {
            "ready": model["ready"] and n_ready > 0, "reason": reason,
            "model": model, "trajectories": rows, "n_ready": n_ready,
            "n_classified": sum(row["result"] is not None for row in rows),
        }

    def run(self, source: str, progress=None) -> None:
        # Recheck inside the worker as well as in the HTTP request handler.
        status = self.status(source)
        if not status["ready"]:
            raise ValueError(status["reason"])
        rows = [row for row in status["trajectories"] if row["ready"]]
        if self._predictor is None:
            print("Loading cached autopilot classifier on CPU...")
            self._predictor = build_classifier_predictor(device="cpu", local_files_only=True)
        failures = []
        for index, row in enumerate(rows):
            rel = row["dir"]
            if progress:
                progress({"label": rel, "frame": index, "total": len(rows)})
            try:
                output = self._output_path(rel)
                output.unlink(missing_ok=True)
                path = trajectory_file(self.triangulation_root, rel, "npz")
                result = self._predictor.predict_trajectory(path, measurement_type="vision")
                if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
                    raise ValueError("Trajectory changed during classification; run again.")
                result = {**result, "trajectory_sha256": row["sha256"]}
                output.parent.mkdir(parents=True, exist_ok=True)
                temporary = output.with_suffix(".json.tmp")
                temporary.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
                temporary.replace(output)
                print(f"{rel}: {result['prediction']} ({result['reason']}) -> {output}")
            except Exception as exc:  # report other runs even when one trajectory fails
                failures.append(rel)
                print(f"{rel}: FAILED: {exc}")
            if progress:
                progress({"label": rel, "frame": index + 1, "total": len(rows)})
        if failures:
            raise RuntimeError(f"Classification failed for: {', '.join(failures)}. See console.")
