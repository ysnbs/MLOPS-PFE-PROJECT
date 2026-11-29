"""Training stage: train YOLO, track the run in MLflow, export the candidate model.

Outputs (DVC-tracked):
  models/candidate/best.pt          the trained weights
  models/candidate/model_card.json  checksum + everything needed to reproduce it
  reports/train.json                final validation metrics (val split)
"""

import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .config import ROOT_DIR, resolve_path
from .tracking import connect, disable_ultralytics_mlflow
from .utils import dvc_hashes, git_info, sha256_file, write_json

CANDIDATE_DIR = Path("models/candidate")


def _clean(name: str) -> str:
    return name.replace("(B)", "").replace(":", "_")


def train_model(config: dict[str, Any], report_path: str | Path) -> Path:
    import mlflow
    import torch
    import ultralytics
    from ultralytics import YOLO

    model_config, training_config = config["model"], config["training"]
    if model_config["device"] != "cpu" and not torch.cuda.is_available():
        raise RuntimeError("CUDA is not available; set model.device: cpu to train on CPU.")

    connect(config)
    disable_ultralytics_mlflow()
    git = git_info()
    inputs = dvc_hashes()
    freeze = subprocess.run(
        [sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True, check=True
    ).stdout

    run_name = f"train-{git['commit'][:7] or 'nogit'}"
    with mlflow.start_run(run_name=run_name) as run:
        mlflow.set_tags(
            {
                "stage": "train",
                "git_commit": git["commit"],
                "git_branch": git["branch"],
                "git_dirty": str(git["dirty"]),
                **{f"dvc_md5.{path}": md5 for path, md5 in inputs.items()},
                "ultralytics": ultralytics.__version__,
                "torch": torch.__version__,
                "cuda": str(torch.version.cuda),
                "python": platform.python_version(),
            }
        )
        mlflow.log_params({**training_config, **{f"model.{k}": v for k, v in model_config.items()}})
        mlflow.log_dict(config, "inputs/config.yaml")
        mlflow.log_artifact(str(resolve_path(config["data"]["yaml"])), "inputs")
        mlflow.log_text(freeze, "inputs/pip_freeze.txt")

        model = YOLO(str(resolve_path(model_config["weights"])))

        def log_epoch(trainer: Any) -> None:
            metrics = {_clean(k): float(v) for k, v in trainer.metrics.items()}
            losses = trainer.label_loss_items(trainer.tloss, prefix="train")
            metrics.update({k: float(v) for k, v in losses.items()})
            mlflow.log_metrics(metrics, step=trainer.epoch)

        model.add_callback("on_fit_epoch_end", log_epoch)
        model.train(
            **training_config,
            data=str(resolve_path(config["data"]["yaml"])),
            device=model_config["device"],
            workers=model_config["workers"],
            project=str(resolve_path(model_config["project"])),
            name=model_config["name"],
            exist_ok=model_config["exist_ok"],
        )

        save_dir = Path(model.trainer.save_dir)
        best = save_dir / "weights" / "best.pt"
        candidate = resolve_path(CANDIDATE_DIR)
        if candidate.exists():
            shutil.rmtree(candidate)
        candidate.mkdir(parents=True)
        weights = candidate / "best.pt"
        shutil.copy2(best, weights)

        final = {_clean(k): float(v) for k, v in model.trainer.metrics.items()}
        card = {
            "weights": "best.pt",
            "sha256": sha256_file(weights),
            "size_bytes": weights.stat().st_size,
            "mlflow_run_id": run.info.run_id,
            "git": git,
            "inputs": inputs,
            "class_names": {int(k): v for k, v in YOLO(str(weights)).names.items()},
            "imgsz": training_config["imgsz"],
            "task": "detect",
            "versions": {
                "ultralytics": ultralytics.__version__,
                "torch": torch.__version__,
                "python": platform.python_version(),
            },
            "val_metrics": final,
        }
        write_json(candidate / "model_card.json", card)
        write_json(report_path, final)

        mlflow.log_artifacts(str(candidate), "model")
        for plot in ("results.png", "confusion_matrix.png", "PR_curve.png", "results.csv"):
            if (save_dir / plot).exists():
                mlflow.log_artifact(str(save_dir / plot), "training")
        mlflow.set_tag("sha256", card["sha256"])

    print(f"Candidate model: {weights.relative_to(ROOT_DIR)} sha256={card['sha256']}")
    return weights
