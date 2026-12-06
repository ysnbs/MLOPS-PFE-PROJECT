"""export_model with ref=local: no MLflow or torch needed."""

import os
import stat
from pathlib import Path

import pytest

import src.release
from src.config import load_config
from src.paths import MODEL_CARD, RELEASE
from src.release import export_model
from src.utils import read_json, sha256_file, write_json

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
    directory = tmp_path / "candidate"
    directory.mkdir()
    (directory / "best.pt").write_bytes(b"weights")
    write_json(directory / MODEL_CARD, {**CARD, "sha256": sha256_file(directory / "best.pt")})
    monkeypatch.setattr(src.release, "CANDIDATE_DIR", directory)
    return directory


def test_local_export(candidate: Path, tmp_path: Path) -> None:
    config = load_config()
    out = tmp_path / "out"
    (out / "stale").mkdir(parents=True)

    release = export_model(config, "local", out)

    assert sorted(p.name for p in out.iterdir()) == sorted(["best.pt", MODEL_CARD, RELEASE])
    assert read_json(out / RELEASE) == release
    assert release["version"] == "dev" and release["ref"] == "local"
    assert release["sha256"] == sha256_file(out / "best.pt") == sha256_file(candidate / "best.pt")
    assert release["operating_threshold"] == float(config["evaluation"]["confidence"])
    assert release["registered_model"] == config["mlflow"]["registered_model"]
    assert release["mlflow_run_id"] == "run123" and release["git_commit"] == "abc123"
    assert release["imgsz"] == 640 and release["class_names"] == CARD["class_names"]
    assert release["exported_at"].endswith("+00:00")


def test_local_export_twice_from_read_only_weights(candidate: Path, tmp_path: Path) -> None:
    # The DVC cache is read-only; copying its mode made the second export's rmtree fail.
    weights = candidate / "best.pt"
    weights.chmod(stat.S_IREAD)
    out = tmp_path / "out"
    try:
        export_model(load_config(), "local", out)
        export_model(load_config(), "local", out)
    finally:
        weights.chmod(stat.S_IREAD | stat.S_IWRITE)
    assert os.access(out / "best.pt", os.W_OK)


def test_local_export_refuses_corrupted_weights(candidate: Path, tmp_path: Path) -> None:
    (candidate / "best.pt").write_bytes(b"corrupted")
    with pytest.raises(SystemExit, match="sha256"):
        export_model(load_config(), "local", tmp_path / "out")
    assert not (tmp_path / "out").exists()
