"""export_model: the local candidate, and registry versions via a fake MLflow (conftest.py)."""

import os
import shutil
import stat
from pathlib import Path

import pytest

from src.config import load_config
from src.paths import DRIFT_REFERENCE, MODEL_CARD, RELEASE
from src.release import export_model
from src.utils import read_json, sha256_file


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
    assert release["imgsz"] == 640
    assert release["class_names"] == read_json(candidate / MODEL_CARD)["class_names"]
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


# --- registry versions (fake MLflow) ---------------------------------------------------------


def registered(candidate: Path, fake_mlflow, tmp_path: Path, reference: bytes | None, **tags):
    """A registry version whose source holds the candidate (and optionally a reference CSV)."""
    source = tmp_path / "version-source"
    shutil.copytree(candidate, source)
    if reference is not None:
        (source / DRIFT_REFERENCE).write_bytes(reference)
    base = {"sha256": sha256_file(candidate / "best.pt"), "operating_threshold": "0.3"}
    return fake_mlflow.add_version({**base, **tags}, source)


def test_registry_export_ships_the_tagged_reference(candidate, fake_mlflow, tmp_path) -> None:
    csv = b"width,height\n1,2\n"
    (tmp_path / "ref.csv").write_bytes(csv)
    tag = sha256_file(tmp_path / "ref.csv")
    registered(candidate, fake_mlflow, tmp_path, csv, drift_reference_sha256=tag)

    release = export_model(load_config(), "1", tmp_path / "out")

    assert release["version"] == "1" and release["drift_reference_sha256"] == tag
    assert (tmp_path / "out" / DRIFT_REFERENCE).read_bytes() == csv


def test_registry_export_of_a_version_without_reference_tag_warns(
    candidate, fake_mlflow, tmp_path, capsys
) -> None:
    # Versions registered before the drift_reference stage existed: API image yes, drift no.
    registered(candidate, fake_mlflow, tmp_path, None)

    release = export_model(load_config(), "1", tmp_path / "out")

    assert release["drift_reference_sha256"] is None
    assert not (tmp_path / "out" / DRIFT_REFERENCE).exists()
    assert "without a drift reference" in capsys.readouterr().out


@pytest.mark.parametrize("reference", [None, b"edited\n"], ids=["missing", "sha-mismatch"])
def test_registry_export_refuses_a_missing_or_altered_reference(
    candidate, fake_mlflow, tmp_path, reference
) -> None:
    registered(candidate, fake_mlflow, tmp_path, reference, drift_reference_sha256="f" * 64)
    with pytest.raises(SystemExit, match="drift_reference_sha256"):
        export_model(load_config(), "1", tmp_path / "out")
    assert not (tmp_path / "out").exists()
