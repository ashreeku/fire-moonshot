"""Prepare selected Hugging Face caches without loading inference models.

Run from a checkout or the Docker image; this is not a firetrack subcommand.
The Hub defaults to ~/.cache/huggingface and honors HF_HOME/HF_HUB_CACHE.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence


# Direct execution adds scripts/, not the checkout root, to Python's path.
# Resolve against this file so the command also works from another directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def download_sam3_model(*, local_files_only: bool = False) -> Path:
    """Cache both files at main, matching sam3==0.1.2's upstream loader.

    Resolving main also caches refs/main, which SAM3 needs for offline lookup.
    Download through the Hub directly so no GPU or SAM3 import is required.
    """
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import GatedRepoError, LocalEntryNotFoundError

    try:
        hf_hub_download(
            repo_id="facebook/sam3", filename="config.json",
            local_files_only=local_files_only,
        )
        checkpoint = hf_hub_download(
            repo_id="facebook/sam3", filename="sam3.pt",
            local_files_only=local_files_only,
        )
    except GatedRepoError as exc:
        raise RuntimeError(
            "SAM3 access was denied. Request access at https://huggingface.co/facebook/sam3 "
            "and use a read token from an approved account to prepare the cache."
        ) from exc
    except LocalEntryNotFoundError as exc:
        raise RuntimeError(
            "SAM3 config.json and sam3.pt must both be cached. "
            "Run 'python scripts/prepare_models.py --sam3' while online with an authorized "
            "Hugging Face token and the same HF_HOME before using offline mode."
        ) from exc
    return Path(checkpoint)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sam3", action="store_true", help="Prepare SAM3 config.json and sam3.pt.")
    parser.add_argument("--classifier", action="store_true", help="Prepare and verify the pinned classifier model.")
    parser.add_argument("--offline-available", action="store_true", help="Check selected caches without network access.")
    args = parser.parse_args(argv)
    if not (args.sam3 or args.classifier):
        parser.error("select at least one model: --sam3, --classifier, or both")

    paths = {}
    if args.sam3:
        paths["sam3"] = str(download_sam3_model(local_files_only=args.offline_available))
    if args.classifier:
        # Reuse runtime manifest validation and SHA256 verification.
        from firetrack.classify import download_classifier_model

        paths["classifier"] = str(download_classifier_model(local_files_only=args.offline_available))
    print(json.dumps(paths, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
