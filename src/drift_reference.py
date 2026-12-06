"""Drift reference stage: the val split as the candidate model sees it.

Outputs (DVC):
  reports/drift_reference.csv   one row per val image, columns src.features.feature_columns
  reports/drift_reference.json  model sha256, csv sha256, row count, threshold, column means

The API logs the same features (src.features) for every /predict; serving.drift compares the
production rows of the last window with this reference. Images are decoded like the API does
(EXIF transpose, RGB) and predicted at the operating threshold (evaluation.confidence) with the
model's own input size. The test split is never read: it stays an unbiased final exam.
"""

import csv
import statistics
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .config import resolve_path
from .dataset import list_images
from .features import detection_features, feature_columns, image_features
from .paths import CANDIDATE_DIR, DRIFT_REFERENCE_CSV, DRIFT_REFERENCE_REPORT
from .utils import int_keys, load_card, read_json, sha256_file, write_json

REFERENCE_SPLIT = "val"


def reference_rows(
    model: Any, images: list[Path], class_names: dict[int, str], settings: dict[str, Any]
) -> Iterator[dict[str, float]]:
    """Feature rows of `images` (`settings`: imgsz, conf, device), one prediction at a time."""
    for path in images:
        with Image.open(path) as raw:
            image = ImageOps.exif_transpose(raw).convert("RGB")
        boxes = model.predict(image, verbose=False, **settings)[0].boxes
        names = [class_names[int(class_id)] for class_id in boxes.cls.tolist()]
        detections = zip(names, boxes.conf.tolist(), strict=True)
        yield {**image_features(image), **detection_features(detections, class_names.values())}


def write_reference(
    model: Any,
    card: dict[str, Any],
    config: dict[str, Any],
    csv_path: Path = DRIFT_REFERENCE_CSV,
    report_path: Path = DRIFT_REFERENCE_REPORT,
) -> dict[str, Any]:
    """Write the reference CSV and its summary for `model` (described by its model `card`)."""
    class_names = int_keys(card["class_names"])
    columns = feature_columns(class_names.values())
    threshold = float(config["evaluation"]["confidence"])
    settings = {"imgsz": card["imgsz"], "conf": threshold, "device": config["model"]["device"]}
    images = list_images(resolve_path(config["data"]["dir"]) / "images" / REFERENCE_SPLIT)
    if not images:
        raise ValueError(f"no {REFERENCE_SPLIT} images in {config['data']['dir']}")

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    values: dict[str, list[float]] = {column: [] for column in columns}
    # LF line endings: DVC hashes raw bytes (same reason as utils.write_json).
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for row in reference_rows(model, images, class_names, settings):
            writer.writerow(row)
            for column in columns:
                values[column].append(row[column])

    summary = {
        "model_sha256": card["sha256"],
        "csv_sha256": sha256_file(csv_path),
        "rows": len(images),
        "split": REFERENCE_SPLIT,
        "threshold": threshold,
        "imgsz": card["imgsz"],
        "columns": columns,
        "means": {column: round(statistics.fmean(v), 4) for column, v in values.items()},
    }
    write_json(report_path, summary)
    return summary


def build_reference(config: dict[str, Any]) -> dict[str, Any]:
    """DVC stage entry point: the reference of the candidate model."""
    from ultralytics import YOLO

    card, weights = load_card(CANDIDATE_DIR)
    summary = write_reference(YOLO(str(weights), task="detect"), card, config)
    print(f"Drift reference: {summary['rows']} {REFERENCE_SPLIT} images -> {DRIFT_REFERENCE_CSV}")
    return summary


def verified_reference(
    model_sha256: str,
    csv_path: Path = DRIFT_REFERENCE_CSV,
    report_path: Path = DRIFT_REFERENCE_REPORT,
) -> Path:
    """The reference CSV, after checking it was built for `model_sha256` and is unchanged."""
    if not (csv_path.exists() and report_path.exists()):
        raise ValueError(f"no drift reference ({csv_path.name}): run `dvc repro drift_reference`")
    summary = read_json(report_path)
    if summary["model_sha256"] != model_sha256:
        raise ValueError(
            f"drift reference was built for model {summary['model_sha256'][:12]}, "
            f"not {model_sha256[:12]}: run `dvc repro drift_reference`"
        )
    if sha256_file(csv_path) != summary["csv_sha256"]:
        raise ValueError(f"{csv_path.name} does not match the sha256 in {report_path.name}")
    return csv_path
