"""Evaluation stage: accuracy on the frozen test set and CPU latency.

Ultralytics prints precision/recall at the F1-optimal confidence. Alerts are
raised at a fixed threshold (`evaluation.confidence`), so we validate with a
low confidence to get full curves, then read precision and recall at the
operating threshold from them.
"""

import statistics
import time
from pathlib import Path
from typing import Any

import numpy as np

from .config import resolve_path
from .dataset import list_images
from .paths import (
    CANDIDATE_DIR,
    EVAL_DIR,
    EVAL_NAME,
    EVAL_PLOTS,
    EVAL_REPORT,
    LATENCY_REPORT,
    MODEL_CARD,
)
from .utils import collect_plots, int_keys, load_card, read_json, write_json

# Test-set plots kept for the pull-request report and MLflow.
EVALUATION_PLOTS = ("confusion_matrix_normalized.png", "BoxPR_curve.png", "BoxR_curve.png")


def metrics_at_threshold(box: Any, names: dict[int, str], threshold: float) -> dict[str, Any]:
    """Per-class precision/recall at `threshold` plus AP, from Ultralytics box metrics."""
    index = int(np.argmin(np.abs(np.asarray(box.px) - threshold)))
    per_class = {}
    for row, class_id in enumerate(box.ap_class_index):
        name = names[int(class_id)]
        per_class[name] = {
            "precision": float(box.p_curve[row][index]),
            "recall": float(box.r_curve[row][index]),
            "ap50": float(box.ap50[row]),
            "ap50_95": float(box.ap[row]),
        }
    return {
        "threshold": threshold,
        "map50": float(box.map50),
        "map50_95": float(box.map),
        "classes": per_class,
    }


def flatten_eval(report: dict[str, Any]) -> dict[str, float]:
    """`map50`, `map50_95` and `<class>_<precision|recall|ap50|ap50_95>` of an eval report."""
    flat = {"map50": report["map50"], "map50_95": report["map50_95"]}
    for name, values in report["classes"].items():
        for key in ("precision", "recall", "ap50", "ap50_95"):
            flat[f"{name}_{key}"] = values[key]
    return flat


def measure_latency(model: Any, images: list[Path], settings: dict[str, Any]) -> dict:
    """Single-image predict latency of a loaded model (`settings`: device, imgsz, warmup, runs)."""
    kwargs = {"imgsz": settings["imgsz"], "device": settings["device"], "verbose": False}
    for image in images[: settings["warmup"]]:
        model.predict(str(image), **kwargs)

    timings = []
    for i in range(settings["runs"]):
        image = images[i % len(images)]
        start = time.perf_counter()
        model.predict(str(image), **kwargs)
        timings.append((time.perf_counter() - start) * 1000)
    timings.sort()
    return {
        "device": settings["device"],
        "imgsz": settings["imgsz"],
        "runs": len(timings),
        "mean_ms": statistics.fmean(timings),
        "p50_ms": timings[len(timings) // 2],
        "p95_ms": timings[min(len(timings) - 1, int(0.95 * len(timings)))],
        "throughput_fps": 1000 / statistics.fmean(timings),
    }


def _spread(items: list[Path], n: int) -> list[Path]:
    """`n` items evenly spaced over the list (the test split is stored in class blocks)."""
    n = min(n, len(items))
    return [items[i * len(items) // n] for i in range(n)]


def evaluate_model(
    config: dict[str, Any],
    eval_report: str | Path = EVAL_REPORT,
    latency_report: str | Path = LATENCY_REPORT,
    weights: str | Path | None = None,
) -> dict[str, Any]:
    from ultralytics import YOLO

    evaluation = config["evaluation"]
    imgsz = config["training"]["imgsz"]
    if weights is None:
        card, weights_path = load_card(CANDIDATE_DIR)
    else:
        weights_path = resolve_path(weights)
        card_path = weights_path.parent / MODEL_CARD
        card = read_json(card_path) if card_path.exists() else None

    model = YOLO(str(weights_path))

    # Latency first, on CPU, before validation moves the model to the training device.
    test_dir = resolve_path(config["data"]["dir"]) / "images" / evaluation["split"]
    images = _spread(list_images(test_dir), max(evaluation["latency"]["runs"], 1))
    latency = measure_latency(model, images, {**evaluation["latency"], "imgsz": imgsz})
    write_json(latency_report, latency)

    metrics = model.val(
        data=str(resolve_path(config["data"]["yaml"])),
        split=evaluation["split"],
        conf=0.001,
        iou=evaluation["iou"],
        imgsz=imgsz,
        device=config["model"]["device"],
        workers=config["model"]["workers"],
        project=str(EVAL_DIR),
        name=EVAL_NAME,
        exist_ok=True,
        plots=True,
    )
    names = int_keys(config["data"]["class_names"])
    report = metrics_at_threshold(metrics.box, names, evaluation["confidence"])
    report["split"] = evaluation["split"]
    write_json(eval_report, report)
    collect_plots(EVAL_DIR / EVAL_NAME, EVALUATION_PLOTS, EVAL_PLOTS)

    if card is not None:
        _log(config, card["mlflow_run_id"], report, latency)
    return {"eval": report, "latency": latency}


def _log(config: dict[str, Any], run_id: str, report: dict, latency: dict) -> None:
    import mlflow

    from .tracking import resume_run

    metrics = {f"test/{key}": value for key, value in flatten_eval(report).items()}
    metrics.update({f"latency/{k}": v for k, v in latency.items() if isinstance(v, (int, float))})
    with resume_run(config, run_id):
        mlflow.log_metrics(metrics)
        mlflow.log_artifacts(str(EVAL_PLOTS), "evaluation")
