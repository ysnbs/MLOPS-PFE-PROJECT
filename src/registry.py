"""Register a gated candidate in the MLflow Model Registry.

Only runs after the gate passed. The weights are downloaded back from the
registry and their checksum compared with the one recorded at training time,
so what is registered is provably the file that was evaluated. The drift reference built
for these weights (drift_reference stage) is added to the registered model directory, with
its checksum as the version tag drift_reference_sha256 (checked again by export-model).
"""

import tempfile
from typing import Any

from .drift_reference import verified_reference
from .paths import CANDIDATE_DIR, GATE_REPORT
from .tracking import registry_client
from .utils import load_card, read_json, sha256_file


def register_candidate(config: dict[str, Any]) -> str:
    from mlflow.artifacts import download_artifacts
    from mlflow.exceptions import MlflowException

    gate = read_json(GATE_REPORT)
    card, weights = load_card(CANDIDATE_DIR)
    if not gate["passed"]:
        raise SystemExit("Refusing to register: quality gate did not pass.")
    on_disk = sha256_file(weights)
    if len({gate["sha256"], card["sha256"], on_disk}) != 1:
        raise SystemExit("Refusing to register: weights changed after the gate ran.")

    client = registry_client(config)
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

    # After the duplicate check: re-running register for a registered model needs no reference.
    try:
        reference = verified_reference(on_disk)
    except ValueError as error:
        raise SystemExit(f"Refusing to register: {error}") from None

    run_id = card["mlflow_run_id"]
    source = f"{client.get_run(run_id).info.artifact_uri}/model"
    # Next to the weights, so the version's model directory carries its own drift baseline.
    client.log_artifact(run_id, str(reference), "model")
    tags = {
        "sha256": card["sha256"],
        "git_commit": card["git"]["commit"],
        "operating_threshold": str(config["evaluation"]["confidence"]),
        "drift_reference_sha256": sha256_file(reference),
        **{f"gate.{k}": str(v) for k, v in gate["metrics"].items()},
    }
    version = client.create_model_version(name, source, run_id=run_id, tags=tags)

    with tempfile.TemporaryDirectory() as tmp:
        local = download_artifacts(artifact_uri=f"{source}/{card['weights']}", dst_path=tmp)
        downloaded = sha256_file(local)
    if downloaded != card["sha256"]:
        client.delete_model_version(name, version.version)
        raise SystemExit(f"Registry copy checksum mismatch ({downloaded}); version deleted.")

    client.set_registered_model_alias(name, settings["candidate_alias"], version.version)
    print(f"Registered {name} v{version.version} as @{settings['candidate_alias']}")
    return version.version


def promote(config: dict[str, Any], version: str) -> None:
    """Point the champion alias at `version` (the model the API image is built from)."""
    settings = config["mlflow"]
    registry_client(config).set_registered_model_alias(
        settings["registered_model"], settings["champion_alias"], version
    )
    print(f"{settings['registered_model']} v{version} is now @{settings['champion_alias']}")
