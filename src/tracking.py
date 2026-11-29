"""MLflow connection helpers."""

import os
import urllib.request
from typing import Any


def tracking_uri(config: dict[str, Any]) -> str:
    return os.environ.get("MLFLOW_TRACKING_URI") or config["mlflow"]["tracking_uri"]


def connect(config: dict[str, Any]) -> str:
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
    mlflow.set_experiment(config["mlflow"]["experiment"])
    return uri


def disable_ultralytics_mlflow() -> None:
    """We log to MLflow ourselves; the built-in callback would duplicate artifacts."""
    from ultralytics import settings

    if settings.get("mlflow"):
        settings.update({"mlflow": False})
