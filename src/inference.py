"""Inference helpers for trained YOLO weights."""

from pathlib import Path
from typing import Any

from .config import resolve_path


def run_inference(
    weights: str | Path,
    source: str | Path,
    config: dict[str, Any],
) -> list[Any]:
    """Run prediction on an image, directory, or video source."""
    from ultralytics import YOLO

    inference_config = config["inference"]
    model = YOLO(str(resolve_path(weights)))
    results = model.predict(
        source=str(resolve_path(source)),
        conf=inference_config["confidence"],
        project=str(resolve_path(inference_config["output_dir"])),
        save=True,
    )
    return list(results)
