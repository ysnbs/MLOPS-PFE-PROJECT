"""Dataset and trained-model validation."""

from pathlib import Path
from typing import Any

import yaml

from .config import resolve_path


def validate_dataset(data_yaml: str | Path) -> dict[str, Any]:
    """Validate that the YOLO dataset declares existing split directories."""
    path = Path(data_yaml)
    with path.open(encoding="utf-8") as file:
        data = yaml.safe_load(file)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid dataset YAML: {path}")

    root = Path(data.get("path", path.parent))
    for split in ("train", "val", "test"):
        split_path = Path(data[split])
        if not split_path.is_absolute():
            split_path = root / split_path
        if not split_path.is_dir():
            raise FileNotFoundError(f"Missing {split} directory: {split_path}")
    return data


def validate_model(
    weights: str | Path, data_yaml: str | Path, config: dict[str, Any]
) -> Any:
    """Run Ultralytics evaluation on the configured split."""
    from ultralytics import YOLO

    validation = config["validation"]
    model = YOLO(str(resolve_path(weights)))
    return model.val(
        data=str(data_yaml),
        split=validation["split"],
        conf=validation["confidence"],
        device=config["model"]["device"],
        workers=config["model"]["workers"],
    )
