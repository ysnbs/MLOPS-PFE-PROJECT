"""Register a gated candidate in the MLflow Model Registry.

Only runs after the gate passed. The weights are downloaded back from the
registry and their checksum compared with the one recorded at training time,
so what is registered is provably the file that was evaluated.
"""

import tempfile
from pathlib import Path
from typing import Any

from .config import resolve_path
from .utils import read_json, sha256_file

CANDIDATE = Path("models/candidate")


def register_candidate(config: dict[str, Any]) -> str:
    from mlflow import MlflowClient
    from mlflow.artifacts import download_artifacts
    from mlflow.exceptions import MlflowException

    from .tracking import connect

    gate = read_json(resolve_path("reports/gate.json"))
    card = read_json(resolve_path(CANDIDATE / "model_card.json"))
    if not gate["passed"]:
        raise SystemExit("Refusing to register: quality gate did not pass.")
    on_disk = sha256_file(resolve_path(CANDIDATE / "best.pt"))
    if len({gate["sha256"], card["sha256"], on_disk}) != 1:
        raise SystemExit("Refusing to register: weights changed after the gate ran.")

    connect(config)
    client = MlflowClient()
    settings = config["mlflow"]
    name = settings["registered_model"]
    try:
        client.get_registered_model(name)
    except MlflowException:
        client.create_registered_model(
            name, description="FireGuard smoke/fire detector (YOLO). See docs/USE_CASE.md."
        )

    for existing in client.search_model_versions(f"name = '{name}'"):
        if existing.tags.get("sha256") == card["sha256"]:
            print(f"Already registered as {name} v{existing.version}")
            return existing.version

    run_id = card["mlflow_run_id"]
    source = f"{client.get_run(run_id).info.artifact_uri}/model"
    tags = {
        "sha256": card["sha256"],
        "git_commit": card["git"]["commit"],
        **{f"gate.{k}": str(v) for k, v in gate["metrics"].items()},
    }
    version = client.create_model_version(name, source, run_id=run_id, tags=tags)

    with tempfile.TemporaryDirectory() as tmp:
        local = download_artifacts(artifact_uri=f"{source}/best.pt", dst_path=tmp)
        downloaded = sha256_file(local)
    if downloaded != card["sha256"]:
        client.delete_model_version(name, version.version)
        raise SystemExit(f"Registry copy checksum mismatch ({downloaded}); version deleted.")

    client.set_registered_model_alias(name, settings["candidate_alias"], version.version)
    print(f"Registered {name} v{version.version} as @{settings['candidate_alias']}")
    return version.version


def promote(config: dict[str, Any], version: str) -> None:
    """Point the champion alias at `version` (staging/prod promotion comes later)."""
    from mlflow import MlflowClient

    from .tracking import connect

    connect(config)
    settings = config["mlflow"]
    MlflowClient().set_registered_model_alias(
        settings["registered_model"], settings["champion_alias"], version
    )
    print(f"{settings['registered_model']} v{version} is now @{settings['champion_alias']}")
