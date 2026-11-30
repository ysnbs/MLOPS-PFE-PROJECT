"""Hyperparameter search: Optuna trials of short YOLO trainings on a train/val subset.

The test split is never used. Each trial trains for `tuning.epochs` on a seeded,
stratified sample of train/val (the dataset is stored in class-ordered blocks,
so a prefix would hold one class only), reports val mAP50 per epoch so the
median pruner can stop weak trials, and is scored at the alert threshold
(`evaluation.confidence`) with the `tuning.objective` weights.

The study lives in an Optuna storage (sqlite by default) and can be resumed;
its fingerprint guards against resuming with settings that change results.
"""

import gc
import hashlib
import json
import os
import random
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from .config import resolve_path
from .dataset import label_path, list_images, parse_label_line
from .evaluate import flatten_eval, metrics_at_threshold
from .paths import TUNE_DIR, TUNING_REPORT
from .tracking import connect, disable_ultralytics_mlflow
from .utils import int_keys, write_json

STORAGE_ENV = "FIREGUARD_OPTUNA_STORAGE"
VAL_MAP50 = "metrics/mAP50(B)"  # Ultralytics trainer.metrics key reported to the pruner
# tuning: fields that do not change trial results, left out of the fingerprint.
NON_RESULT_FIELDS = ("trials", "study", "storage", "experiment", "workers")


def stratified_sample(data_dir: str | Path, split: str, fraction: float, seed: int) -> list[Path]:
    """A seeded share of every class group (set of class ids in an image) of `split`."""
    if split == "test":
        raise ValueError("Tuning must never use the frozen test split.")
    if not 0 < fraction <= 1:
        raise ValueError(f"fraction must be in (0, 1], got {fraction}")
    root = resolve_path(data_dir)
    groups: dict[tuple[int, ...], list[Path]] = {}
    for image in list_images(root / "images" / split):
        label = label_path(root, split, image)
        lines = label.read_text(encoding="utf-8").splitlines() if label.exists() else []
        classes = tuple(sorted({parse_label_line(line)[0] for line in lines if line.strip()}))
        groups.setdefault(classes, []).append(image)  # () = background (no boxes)

    rng = random.Random(seed)
    sample = []
    for key in sorted(groups):
        images = groups[key]
        sample += rng.sample(images, max(1, round(fraction * len(images))))
    return sorted(sample)


def build_subsets(config: dict[str, Any], tuning: dict[str, Any]) -> Path:
    """Write the train/val image lists and an Ultralytics dataset yaml (no test key)."""
    data_dir = config["data"]["dir"]
    target = TUNE_DIR / "data"
    target.mkdir(parents=True, exist_ok=True)
    dataset: dict[str, Any] = {"path": str(resolve_path(data_dir))}
    for split in ("train", "val"):
        images = stratified_sample(data_dir, split, tuning[f"{split}_fraction"], tuning["seed"])
        listing = target / f"{split}.txt"
        listing.write_text("".join(f"{image}\n" for image in images), encoding="utf-8")
        dataset[split] = str(listing)
        print(f"Tuning subset {split}: {len(images)} images")
    dataset["names"] = int_keys(config["data"]["class_names"])
    data_yaml = target / "tune.yaml"
    data_yaml.write_text(yaml.safe_dump(dataset, sort_keys=False), encoding="utf-8")
    return data_yaml


def suggest_params(trial: Any, space: dict[str, dict[str, Any]]) -> dict[str, float]:
    return {
        name: trial.suggest_float(name, spec["low"], spec["high"], log=spec.get("log", False))
        for name, spec in space.items()
    }


def score(metrics: dict[str, float], weights: dict[str, float]) -> float:
    """Weighted sum of metrics (keys as in evaluate.flatten_eval, e.g. fire_recall)."""
    return sum(weight * metrics[key] for key, weight in weights.items())


def baseline_params(
    training: dict[str, Any], defaults: dict[str, Any], space: dict[str, dict[str, Any]]
) -> dict[str, float]:
    """Current values of the searched params: `training:`, else the Ultralytics default.

    Values outside the search bounds are left out (Optuna then samples them).
    """
    params = {}
    for name, spec in space.items():
        value = training.get(name, defaults.get(name))
        if isinstance(value, (int, float)) and spec["low"] <= value <= spec["high"]:
            params[name] = float(value)
    return params


def tuning_fingerprint(config: dict[str, Any]) -> str:
    """sha256 of every setting that changes trial results (not trials/study/storage...)."""
    tuning = {k: v for k, v in config["tuning"].items() if k not in NON_RESULT_FIELDS}
    payload = {
        "training": config["training"],
        "tuning": tuning,
        "weights": config["model"]["weights"],
        "confidence": config["evaluation"]["confidence"],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def apply_command(params: dict[str, float], training: dict[str, Any]) -> str:
    """`dvc exp run` setting the params in `training:` (`++` adds keys not there yet)."""
    sets = [f"-S {'' if k in training else '++'}training.{k}={v:.6g}" for k, v in params.items()]
    return " ".join(["dvc exp run", *sets])


def _storage_url(tuning: dict[str, Any]) -> str:
    url = os.environ.get(STORAGE_ENV) or tuning["storage"]
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    return url


def _trial_summary(trial: Any) -> dict[str, Any]:
    return {
        "number": trial.number,
        "params": trial.params,
        "score": trial.value,
        "metrics": trial.user_attrs.get("metrics", {}),
    }


def run_tuning(
    config: dict[str, Any],
    trials: int | None = None,
    epochs: int | None = None,
    study_name: str | None = None,
) -> dict[str, Any]:
    import warnings

    import mlflow
    import optuna
    import torch
    from ultralytics import YOLO
    from ultralytics.utils import DEFAULT_CFG_DICT

    tuning = {**config["tuning"]}
    if epochs is not None:
        tuning["epochs"] = epochs
    trials = tuning["trials"] if trials is None else trials
    study_name = study_name or tuning["study"]
    training, model_config = config["training"], config["model"]
    if model_config["device"] != "cpu" and not torch.cuda.is_available():
        raise RuntimeError("CUDA is not available; set model.device: cpu to tune on CPU.")
    fingerprint = tuning_fingerprint({**config, "tuning": tuning})
    names = int_keys(config["data"]["class_names"])

    warnings.filterwarnings("ignore", category=optuna.exceptions.ExperimentalWarning)
    study = optuna.create_study(
        study_name=study_name,
        storage=_storage_url(tuning),
        sampler=optuna.samplers.TPESampler(seed=tuning["seed"], multivariate=True),
        pruner=optuna.pruners.MedianPruner(**tuning["pruner"]),
        direction="maximize",
        load_if_exists=True,
    )
    stored = study.user_attrs.get("fingerprint")
    if stored is None:
        study.set_user_attr("fingerprint", fingerprint)
    elif stored != fingerprint:
        raise RuntimeError(
            f"Study {study_name!r} was created with different training/tuning settings "
            f"(fingerprint {stored[:12]} != {fingerprint[:12]}). Use a new --study name."
        )
    if not study.trials:
        study.enqueue_trial(baseline_params(training, DEFAULT_CFG_DICT, tuning["space"]))

    data_yaml = build_subsets(config, tuning)
    connect(config, experiment=tuning["experiment"])
    disable_ultralytics_mlflow()

    def train_trial(trial: Any) -> float:
        params = suggest_params(trial, tuning["space"])
        mlflow.log_params({**params, "trial": trial.number, "epochs": tuning["epochs"]})
        state = {"epoch": None, "reported": set(), "seconds": []}
        model = YOLO(str(resolve_path(model_config["weights"])))

        def on_train_epoch_end(trainer: Any) -> None:
            state["epoch"] = trainer.epoch

        def on_fit_epoch_end(trainer: Any) -> None:
            # final_eval() runs this callback again with epoch + 1: only report real epochs.
            epoch = trainer.epoch
            if epoch != state["epoch"] or epoch in state["reported"]:
                return
            state["reported"].add(epoch)
            state["seconds"].append(trainer.epoch_time)
            value = float(trainer.metrics[VAL_MAP50])
            losses = trainer.label_loss_items(trainer.tloss, prefix="train")
            mlflow.log_metrics(
                {"val/map50": value, **{k: float(v) for k, v in losses.items()}}, step=epoch
            )
            print(f"Trial {trial.number} epoch {epoch + 1}: val mAP50 {value:.4f}")
            trial.report(value, epoch)
            if trial.should_prune():
                raise optuna.TrialPruned(f"pruned at epoch {epoch + 1}")

        model.add_callback("on_train_epoch_end", on_train_epoch_end)
        model.add_callback("on_fit_epoch_end", on_fit_epoch_end)
        trial_dir = TUNE_DIR / f"trial-{trial.number}"
        try:
            model.train(
                **{
                    **training,
                    **tuning["overrides"],
                    **params,
                    "data": str(data_yaml),
                    "epochs": tuning["epochs"],
                    "device": model_config["device"],
                    "workers": tuning["workers"],
                    "project": str(TUNE_DIR),
                    "name": trial_dir.name,
                    "exist_ok": True,
                    "val": True,
                }
            )
            box = model.trainer.validator.metrics.box  # final validation of best.pt
            report = metrics_at_threshold(box, names, config["evaluation"]["confidence"])
            metrics = flatten_eval(report)
            value = score(metrics, tuning["objective"])
            trial.set_user_attr("metrics", metrics)
            trial.set_user_attr("epoch_seconds", state["seconds"])
            mlflow.log_metrics({**{f"val/{k}": v for k, v in metrics.items()}, "score": value})
            return value
        finally:
            trainer = model.trainer
            # A prune or crash skips the trainer's own loader shutdown; free the workers.
            for loader in (
                getattr(trainer, "train_loader", None),
                getattr(trainer, "test_loader", None),
            ):
                if hasattr(loader, "close"):
                    loader.close()
            del model, trainer
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            shutil.rmtree(trial_dir, ignore_errors=True)  # weights are large; keep the study only

    def objective(trial: Any) -> float:
        with mlflow.start_run(run_name=f"trial-{trial.number}", nested=True):
            try:
                value = train_trial(trial)
            except optuna.TrialPruned:
                mlflow.set_tag("state", "PRUNED")
                raise
            except Exception:
                mlflow.set_tag("state", "FAIL")
                raise
            mlflow.set_tag("state", "COMPLETE")
            print(f"Trial {trial.number}: score {value:.4f}")
            return value

    with mlflow.start_run(run_name=f"tune-{study_name}"):
        mlflow.set_tags({"stage": "tune", "study": study_name, "fingerprint": fingerprint})
        print(f"Study {study_name}: {len(study.trials)} existing trials, running {trials} more")
        study.optimize(
            objective,
            n_trials=trials,
            gc_after_trial=True,
            catch=(torch.cuda.OutOfMemoryError,),
        )
        report = _report(study, fingerprint, training, tuning["seed"])
        mlflow.log_dict(report, "tuning/tuning.json")

    write_json(TUNING_REPORT, report)
    if report["best"]:
        print(f"Best score {report['best']['score']:.4f} (trial {report['best']['number']})")
        print(report["apply_command"])
    else:
        print("No completed trial yet.")
    return report


def _report(study: Any, fingerprint: str, training: dict[str, Any], seed: int) -> dict[str, Any]:
    import optuna

    complete = study.get_trials(deepcopy=False, states=(optuna.trial.TrialState.COMPLETE,))
    first = study.trials[0] if study.trials else None  # the enqueued baseline
    baseline_done = first is not None and first.state == optuna.trial.TrialState.COMPLETE
    best = _trial_summary(study.best_trial) if complete else None
    importances = {}
    if len(complete) >= 2:
        evaluator = optuna.importance.FanovaImportanceEvaluator(seed=seed)
        importances = optuna.importance.get_param_importances(study, evaluator=evaluator)
    return {
        "study": study.study_name,
        "fingerprint": fingerprint,
        "trials": dict(Counter(trial.state.name for trial in study.trials)),
        "baseline": _trial_summary(first) if baseline_done else None,
        "best": best,
        "importances": importances,
        "apply_command": apply_command(best["params"], training) if best else "",
    }
