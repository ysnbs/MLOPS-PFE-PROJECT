"""Shared fixtures: a local candidate model and a fake MLflow (no MLflow install needed)."""

import shutil
import sys
import types
from pathlib import Path
from typing import Any

import pytest

import src.release
from src.paths import MODEL_CARD
from src.utils import sha256_file, write_json

CARD = {
    "weights": "best.pt",
    "class_names": {"0": "smoke", "1": "fire"},
    "imgsz": 640,
    "mlflow_run_id": "run123",
    "git": {"commit": "abc123", "branch": "", "dirty": False},
    "task": "detect",
}


@pytest.fixture
def candidate(tmp_path: Path, monkeypatch) -> Path:
    """models/candidate stand-in: weights plus a model card with their sha256."""
    directory = tmp_path / "candidate"
    directory.mkdir()
    (directory / "best.pt").write_bytes(b"weights")
    write_json(directory / MODEL_CARD, {**CARD, "sha256": sha256_file(directory / "best.pt")})
    monkeypatch.setattr(src.release, "CANDIDATE_DIR", directory)
    return directory


class FakeMlflowError(Exception):
    """Stands in for mlflow.exceptions.MlflowException."""


def download_artifacts(artifact_uri: str, dst_path: str) -> str:
    """Local-directory "artifact store": copies a file or a directory into dst_path."""
    source = Path(artifact_uri)
    target = Path(dst_path) / source.name
    if source.is_dir():
        shutil.copytree(source, target)
    else:
        shutil.copyfile(source, target)
    return str(target)


class FakeClient:
    """The MlflowClient calls made by src.registry and src.release, on a local directory."""

    def __init__(self, store: Path) -> None:
        self.store = store
        self.versions: list[types.SimpleNamespace] = []
        self.aliases: dict[str, str] = {}

    def add_version(self, tags: dict[str, str], source: Path) -> types.SimpleNamespace:
        version = types.SimpleNamespace(
            version=str(len(self.versions) + 1), tags=tags, source=str(source)
        )
        self.versions.append(version)
        return version

    def get_registered_model(self, name: str) -> None:
        if not self.versions:
            raise FakeMlflowError(name)

    def create_registered_model(self, name: str, description: str) -> None:
        pass

    def search_model_versions(self, query: str) -> list[types.SimpleNamespace]:
        return list(self.versions)

    def get_model_version(self, name: str, version: str) -> types.SimpleNamespace:
        return self.versions[int(version) - 1]

    def get_model_version_by_alias(self, name: str, alias: str) -> types.SimpleNamespace:
        return self.get_model_version(name, self.aliases[alias])

    def get_run(self, run_id: str) -> types.SimpleNamespace:
        return types.SimpleNamespace(info=types.SimpleNamespace(artifact_uri=str(self.store)))

    def log_artifact(self, run_id: str, local_path: str, artifact_path: str) -> None:
        shutil.copyfile(local_path, self.store / artifact_path / Path(local_path).name)

    def create_model_version(
        self, name: str, source: str, run_id: str, tags: dict[str, str]
    ) -> types.SimpleNamespace:
        return self.add_version(tags, Path(source))

    def set_registered_model_alias(self, name: str, alias: str, version: str) -> None:
        self.aliases[alias] = version


@pytest.fixture
def fake_mlflow(tmp_path: Path, monkeypatch) -> FakeClient:
    """A FakeClient behind registry_client(), and fake mlflow.artifacts/exceptions modules."""
    import src.registry

    modules: dict[str, Any] = {
        "mlflow": types.ModuleType("mlflow"),
        "mlflow.artifacts": types.ModuleType("mlflow.artifacts"),
        "mlflow.exceptions": types.ModuleType("mlflow.exceptions"),
    }
    modules["mlflow.artifacts"].download_artifacts = download_artifacts
    modules["mlflow.exceptions"].MlflowException = FakeMlflowError
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    store = tmp_path / "mlflow-artifacts"
    (store / "model").mkdir(parents=True)
    client = FakeClient(store)
    for module in (src.release, src.registry):
        monkeypatch.setattr(module, "registry_client", lambda config: client)
    return client
