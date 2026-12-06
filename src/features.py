"""Per-image features for monitoring: the API's prediction log and the drift reference.

One implementation on purpose: the reference (val split, drift_reference stage) and the
production rows (one JSON log line per /predict) must be computed identically, or the drift
report would measure the code difference instead of the data. Cheap by design: the image
statistics come from a box-reduced grayscale copy, the rest from the detections.
"""

from collections.abc import Iterable

from PIL import Image, ImageStat

# Long side of the grayscale copy the statistics are computed on (integer box reduction).
STATS_SIDE = 640


def image_features(image: Image.Image) -> dict[str, float]:
    """Width, height (pixels), brightness (mean gray 0-255) and contrast (gray std dev)."""
    factor = max(1, max(image.size) // STATS_SIDE)
    gray = image.convert("L")
    if factor > 1:
        gray = gray.reduce(factor)
    stats = ImageStat.Stat(gray)
    return {
        "width": image.width,
        "height": image.height,
        "brightness": round(stats.mean[0], 2),
        "contrast": round(stats.stddev[0], 2),
    }


def detection_features(
    detections: Iterable[tuple[str, float]], class_names: Iterable[str]
) -> dict[str, float]:
    """Box count, then per class the box count and the highest confidence (0 when none)."""
    names = list(class_names)
    counts = dict.fromkeys(names, 0)
    best = dict.fromkeys(names, 0.0)
    for name, confidence in detections:
        counts[name] += 1
        best[name] = max(best[name], confidence)
    row: dict[str, float] = {"n_boxes": sum(counts.values())}
    for name in names:
        row[f"count_{name}"] = counts[name]
        row[f"max_conf_{name}"] = round(best[name], 4)
    return row


def feature_columns(class_names: Iterable[str]) -> list[str]:
    """Column order of a feature row (the drift reference CSV header)."""
    names = list(class_names)
    columns = ["width", "height", "brightness", "contrast", "n_boxes"]
    for name in names:
        columns += [f"count_{name}", f"max_conf_{name}"]
    return columns
