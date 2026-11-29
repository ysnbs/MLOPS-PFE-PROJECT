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
from .utils import read_json, write_json

CANDIDATE = Path("models/candidate")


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


def measure_latency(weights: str | Path, images: list[Path], settings: dict[str, Any]) -> dict:
    from ultralytics import YOLO

    model = YOLO(str(weights))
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


def evaluate_model(
    config: dict[str, Any],
    eval_report: str | Path,
    latency_report: str | Path,
    weights: str | Path | None = None,
) -> dict[str, Any]:
    from ultralytics import YOLO

    evaluation = config["evaluation"]
    weights_path = resolve_path(weights or CANDIDATE / "best.pt")
    names = {int(k): v for k, v in config["data"]["class_names"].items()}

    model = YOLO(str(weights_path))
    metrics = model.val(
        data=str(resolve_path(config["data"]["yaml"])),
        split=evaluation["split"],
        conf=0.001,
        iou=evaluation["iou"],
        imgsz=evaluation["latency"]["imgsz"],
        device=config["model"]["device"],
        workers=config["model"]["workers"],
        project=str(resolve_path("runs/eval")),
        name="candidate",
        exist_ok=True,
        plots=True,
    )
    report = metrics_at_threshold(metrics.box, names, evaluation["confidence"])
    report["split"] = evaluation["split"]
    write_json(eval_report, report)

    test_dir = resolve_path(config["data"]["dir"]) / "images" / evaluation["split"]
    images = sorted(test_dir.glob("*.jpg"))[: max(evaluation["latency"]["runs"], 1)]
    latency = measure_latency(weights_path, images, evaluation["latency"])
    write_json(latency_report, latency)

    card_path = weights_path.parent / "model_card.json"
    if card_path.exists():
        _log(config, read_json(card_path)["mlflow_run_id"], report, latency)
    return {"eval": report, "latency": latency}


def _log(config: dict[str, Any], run_id: str, report: dict, latency: dict) -> None:
    import mlflow

    from .tracking import connect

    connect(config)
    flat = {"test/map50": report["map50"], "test/map50_95": report["map50_95"]}
    for name, values in report["classes"].items():
        flat.update({f"test/{name}_{key}": value for key, value in values.items()})
    flat.update({f"latency/{k}": v for k, v in latency.items() if isinstance(v, (int, float))})
    with mlflow.start_run(run_id=run_id):
        mlflow.log_metrics(flat)
        eval_dir = resolve_path("runs/eval/candidate")
        for plot in ("confusion_matrix.png", "BoxPR_curve.png", "BoxR_curve.png"):
            if (eval_dir / plot).exists():
                mlflow.log_artifact(str(eval_dir / plot), "evaluation")
