"""register_candidate through a fake MLflow (tests/conftest.py): the drift reference rules."""

from pathlib import Path

import pytest

import src.drift_reference
import src.registry
from src.config import load_config
from src.paths import DRIFT_REFERENCE, MODEL_CARD
from src.registry import register_candidate
from src.utils import sha256_file, write_json


@pytest.fixture
def gated(candidate: Path, fake_mlflow, tmp_path: Path, monkeypatch) -> str:
    """A candidate that passed the gate; the run's artifact store already holds its weights."""
    sha256 = sha256_file(candidate / "best.pt")
    gate = tmp_path / "gate.json"
    write_json(gate, {"passed": True, "sha256": sha256, "metrics": {"map50": 0.6}})
    monkeypatch.setattr(src.registry, "GATE_REPORT", gate)
    monkeypatch.setattr(src.registry, "CANDIDATE_DIR", candidate)
    for name in ("best.pt", MODEL_CARD):
        (fake_mlflow.store / "model" / name).write_bytes((candidate / name).read_bytes())
    return sha256


def use_reference(monkeypatch, tmp_path: Path, model_sha256: str | None) -> Path:
    """The real verified_reference on a tmp reference built for `model_sha256` (None: absent)."""
    csv, report = tmp_path / DRIFT_REFERENCE, tmp_path / "drift_reference.json"
    if model_sha256 is not None:
        csv.write_bytes(b"width,height\n1,2\n")
        write_json(report, {"model_sha256": model_sha256, "csv_sha256": sha256_file(csv)})

    def verified(sha256: str) -> Path:
        return src.drift_reference.verified_reference(sha256, csv, report)

    monkeypatch.setattr(src.registry, "verified_reference", verified)
    return csv


def test_register_ships_the_reference_with_the_version(
    gated: str, fake_mlflow, tmp_path: Path, monkeypatch
) -> None:
    csv = use_reference(monkeypatch, tmp_path, gated)

    version = register_candidate(load_config())

    tags = fake_mlflow.versions[0].tags
    assert version == "1" and tags["sha256"] == gated
    assert tags["drift_reference_sha256"] == sha256_file(csv)
    assert (fake_mlflow.store / "model" / DRIFT_REFERENCE).read_bytes() == csv.read_bytes()


@pytest.mark.parametrize("built_for", [None, "b" * 64], ids=["missing", "other-model"])
def test_register_refuses_without_a_matching_reference(
    gated: str, fake_mlflow, tmp_path: Path, monkeypatch, built_for: str | None
) -> None:
    use_reference(monkeypatch, tmp_path, built_for)
    with pytest.raises(SystemExit, match="Refusing to register"):
        register_candidate(load_config())
    assert fake_mlflow.versions == []


def test_register_again_needs_no_reference(
    gated: str, fake_mlflow, tmp_path: Path, monkeypatch, capsys
) -> None:
    # Re-running register for weights already in the registry is a no-op, even if the
    # local reference is gone or stale since.
    fake_mlflow.add_version({"sha256": gated}, fake_mlflow.store / "model")
    use_reference(monkeypatch, tmp_path, None)

    assert register_candidate(load_config()) == "1"
    assert len(fake_mlflow.versions) == 1
    assert "Already registered" in capsys.readouterr().out
