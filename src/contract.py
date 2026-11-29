"""Input/output compatibility check against contracts/model_contract.yaml."""

from pathlib import Path
from typing import Any

import numpy as np
import yaml

from .paths import CONTRACT
from .utils import int_keys


def load_contract(path: str | Path = CONTRACT) -> dict[str, Any]:
    """The model I/O contract (task, class names, imgsz, input/output rules)."""
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def check_detections(result: Any, width: int, height: int, contract: dict) -> list[str]:
    """Validate one Ultralytics result against the output contract."""
    problems = []
    boxes = result.boxes
    if tuple(result.orig_shape) != (height, width):
        problems.append(f"orig_shape {tuple(result.orig_shape)} != {(height, width)}")
    xyxy = np.asarray(boxes.xyxy.cpu()) if len(boxes) else np.zeros((0, 4))
    conf = np.asarray(boxes.conf.cpu()) if len(boxes) else np.zeros(0)
    cls = np.asarray(boxes.cls.cpu()) if len(boxes) else np.zeros(0)
    if xyxy.ndim != 2 or xyxy.shape[1] != 4:
        problems.append(f"xyxy shape {xyxy.shape} is not (N, 4)")
        return problems
    if not (len(xyxy) == len(conf) == len(cls)):
        problems.append("xyxy/conf/cls lengths differ")
    if ((conf < 0) | (conf > 1)).any():
        problems.append("confidence outside [0, 1]")
    allowed = set(int_keys(contract["class_names"]))
    if not {int(c) for c in cls} <= allowed:
        problems.append(f"unknown class ids {sorted({int(c) for c in cls} - allowed)}")
    tol = contract["output"]["box_tolerance_px"]
    if len(xyxy) and (
        (xyxy[:, 0] < -tol).any()
        or (xyxy[:, 1] < -tol).any()
        or (xyxy[:, 2] > width + tol).any()
        or (xyxy[:, 3] > height + tol).any()
        or (xyxy[:, 2] < xyxy[:, 0]).any()
        or (xyxy[:, 3] < xyxy[:, 1]).any()
    ):
        problems.append("boxes outside the image or with negative size")
    return problems


def check_model_contract(
    model: Any, contract: dict[str, Any], sample_images: list[Path]
) -> dict[str, Any]:
    """Verify a loaded YOLO model's task, classes and I/O on synthetic and real images."""
    from PIL import Image

    problems = []
    if model.task != contract["task"]:
        problems.append(f"task {model.task!r} != {contract['task']!r}")
    names = int_keys(model.names)
    expected = int_keys(contract["class_names"])
    if names != expected:
        problems.append(f"class names {names} != {expected}")

    rng = np.random.default_rng(0)
    inputs = []
    for width, height in contract["input"]["sizes"]:
        for mode in contract["input"]["modes"]:
            pixels = rng.integers(0, 255, (height, width, 3), dtype=np.uint8)
            inputs.append((f"{width}x{height} {mode}", Image.fromarray(pixels).convert(mode)))
    inputs += [(f"real {path.name}", Image.open(path)) for path in sample_images]

    detections = 0
    for label, image in inputs:
        width, height = image.size
        try:
            result = model.predict(image, imgsz=contract["imgsz"], device="cpu", verbose=False)[0]
        except Exception as error:
            problems.append(f"{label}: inference failed ({error})")
            continue
        detections += len(result.boxes)
        problems += [f"{label}: {p}" for p in check_detections(result, width, height, contract)]
    if sample_images and detections == 0:
        problems.append("no detections on real fire/smoke images; output path untested")

    return {"passed": not problems, "inputs_checked": len(inputs), "problems": problems}
