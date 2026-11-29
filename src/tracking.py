"""MLflow connection helpers."""

import os
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


def tracking_uri(config: dict[str, Any]) -> str:
    return os.environ.get("MLFLOW_TRACKING_URI") or config["mlflow"]["tracking_uri"]


def connect(config: dict[str, Any], experiment: str | None = None) -> str:
    """Point MLflow at the tracking server and fail fast if it is unreachable."""
    import mlflow

    uri = tracking_uri(config)
    if uri.startswith("http"):
        try:
            with urllib.request.urlopen(f"{uri.rstrip('/')}/health", timeout=5) as response:
                response.read()
        except OSError as error:
            raise RuntimeError(
                f"MLflow server not reachable at {uri} ({error}). "
                "Start it with scripts/start_mlflow.ps1."
            ) from error
    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment(experiment or config["mlflow"]["experiment"])
    return uri


@contextmanager
def resume_run(config: dict[str, Any], run_id: str) -> Iterator[Any]:
    """Connect and reopen an existing run (e.g. the training run) to add to it."""
    import mlflow

    connect(config)
    # The run may live in another experiment (e.g. a smoke-test experiment); MLflow
    # refuses to resume it unless that experiment is the active one.
    mlflow.set_experiment(experiment_id=mlflow.get_run(run_id).info.experiment_id)
    with mlflow.start_run(run_id=run_id) as run:
        yield run


def registry_client(config: dict[str, Any]) -> Any:
    """An MlflowClient connected to the configured tracking server / registry."""
    from mlflow import MlflowClient

    connect(config)
    return MlflowClient()


def disable_ultralytics_mlflow() -> None:
    """We log to MLflow ourselves; the built-in callback would duplicate artifacts."""
    from ultralytics import settings

    if settings.get("mlflow"):
        settings.update({"mlflow": False})
