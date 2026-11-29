"""Inference helpers for trained YOLO weights."""

from pathlib import Path
from typing import Any

from .config import resolve_path
from .paths import CANDIDATE_DIR
from .utils import load_card


def run_inference(
    config: dict[str, Any], source: str | Path, weights: str | Path | None = None
) -> list[Any]:
    """Run prediction on an image, directory, or video source (default: the candidate)."""
    from ultralytics import YOLO

    if weights is None:
        _, weights = load_card(CANDIDATE_DIR)
    model = YOLO(str(resolve_path(weights)))
    results = model.predict(
        source=str(resolve_path(source)),
        conf=config["evaluation"]["confidence"],
        project=str(resolve_path(config["inference"]["output_dir"])),
        save=True,
    )
    return list(results)
