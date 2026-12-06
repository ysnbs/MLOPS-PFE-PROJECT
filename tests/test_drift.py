"""Monitoring features (src/features.py), the drift reference stage and the drift job.

No GPU, torch, Loki or Pushgateway: the model and the HTTP calls are fakes.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import numpy as np
import pytest
from PIL import Image

import src.release
from serving import drift
from serving.drift import DriftSettings, fetch_rows, parse_streams
from src.config import load_config
from src.drift_reference import verified_reference as check_reference
from src.drift_reference import write_reference
from src.features import detection_features, feature_columns, image_features
from src.paths import DRIFT_REFERENCE, RELEASE
from src.release import export_model
from src.utils import read_json, sha256_file, write_json

CLASSES = {0: "smoke", 1: "fire"}
COLUMNS = feature_columns(CLASSES.values())


# --- shared features -------------------------------------------------------------------------


def test_image_features_of_a_uniform_image() -> None:
    features = image_features(Image.new("RGB", (40, 30), (100, 100, 100)))
    assert features == {"width": 40, "height": 30, "brightness": 100.0, "contrast": 0.0}


def test_large_images_are_reduced_but_report_their_real_size() -> None:
    image = Image.new("RGB", (4000, 3000), (200, 200, 200))
    features = image_features(image)
    assert (features["width"], features["height"]) == (4000, 3000)
    assert features["brightness"] == 200.0


def test_contrast_grows_with_spread() -> None:
    flat = Image.new("L", (64, 64), 128).convert("RGB")
    halves = Image.fromarray(np.repeat([[0] * 32 + [255] * 32], 64, axis=0).astype(np.uint8))
    assert image_features(halves.convert("RGB"))["contrast"] > image_features(flat)["contrast"]


def test_detection_features_count_and_keep_the_max() -> None:
    row = detection_features([("fire", 0.4), ("fire", 0.9), ("smoke", 0.3)], CLASSES.values())
    assert row == {
        "n_boxes": 3,
        "count_smoke": 1,
        "max_conf_smoke": 0.3,
        "count_fire": 2,
        "max_conf_fire": 0.9,
    }
    empty = detection_features([], CLASSES.values())
    assert empty["n_boxes"] == 0 and empty["max_conf_fire"] == 0.0
    assert list(image_features(Image.new("RGB", (2, 2)))) + list(empty) == COLUMNS


# --- drift reference stage -------------------------------------------------------------------


class FakeBoxes:
    def __init__(self, cls: list[int], conf: list[float]) -> None:
        self.cls, self.conf = np.asarray(cls), np.asarray(conf)


class FakeResult:
    def __init__(self, boxes: FakeBoxes) -> None:
        self.boxes = boxes


class FakeYolo:
    """One fire box on bright images, nothing on dark ones; records the predict settings."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def predict(self, image: Image.Image, **kwargs) -> list[FakeResult]:
        assert image.mode == "RGB"
        self.calls.append(kwargs)
        bright = cast(tuple[int, int, int], image.getpixel((0, 0)))[0] > 100
        return [FakeResult(FakeBoxes([1] if bright else [], [0.8] if bright else []))]


@pytest.fixture
def dataset(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    for split, colors in (("val", [200, 20, 220]), ("test", [250])):
        folder = root / "images" / split
        folder.mkdir(parents=True)
        for i, gray in enumerate(colors):
            Image.new("RGB", (64, 48), (gray, gray, gray)).save(folder / f"{split}{i}.png")
    return root


def reference_config(dataset: Path) -> dict:
    config = load_config()
    config["data"]["dir"] = str(dataset)
    config["model"]["device"] = "cpu"
    return config


CARD = {"sha256": "a" * 64, "class_names": {"0": "smoke", "1": "fire"}, "imgsz": 640}


def test_reference_stage_uses_val_only_at_the_operating_threshold(
    dataset: Path, tmp_path: Path
) -> None:
    model, config = FakeYolo(), reference_config(dataset)
    csv_path, report = tmp_path / "out" / DRIFT_REFERENCE, tmp_path / "out" / "ref.json"

    summary = write_reference(model, CARD, config, csv_path, report)

    assert len(model.calls) == 3  # the 3 val images; the test image is never predicted
    assert {c["conf"] for c in model.calls} == {config["evaluation"]["confidence"]}
    assert {c["imgsz"] for c in model.calls} == {640}
    lines = csv_path.read_bytes().split(b"\n")
    assert b"\r" not in csv_path.read_bytes()
    assert lines[0].decode().split(",") == COLUMNS
    assert summary["rows"] == 3 and summary["split"] == "val"
    assert summary["model_sha256"] == CARD["sha256"]
    assert summary["csv_sha256"] == sha256_file(csv_path)
    assert summary["means"]["count_fire"] == pytest.approx(2 / 3, abs=1e-4)
    assert read_json(report) == summary
    assert check_reference(CARD["sha256"], csv_path, report) == csv_path


def test_reference_is_refused_for_another_model_or_when_edited(
    dataset: Path, tmp_path: Path
) -> None:
    csv_path, report = tmp_path / DRIFT_REFERENCE, tmp_path / "ref.json"
    write_reference(FakeYolo(), CARD, reference_config(dataset), csv_path, report)
    with pytest.raises(ValueError, match="built for model"):
        check_reference("b" * 64, csv_path, report)
    csv_path.write_text(csv_path.read_text() + "1,1,1,1,1,1,1,1,1\n")
    with pytest.raises(ValueError, match="does not match"):
        check_reference(CARD["sha256"], csv_path, report)
    with pytest.raises(ValueError, match="no drift reference"):
        check_reference(CARD["sha256"], tmp_path / "missing.csv", report)


@pytest.mark.usefixtures("candidate")
def test_export_ships_the_matching_reference(tmp_path: Path, monkeypatch) -> None:
    reference = tmp_path / "ref.csv"
    reference.write_text(",".join(COLUMNS) + "\n", encoding="utf-8")
    monkeypatch.setattr(src.release, "verified_reference", lambda _sha256: reference)

    release = export_model(load_config(), "local", tmp_path / "out")

    assert (tmp_path / "out" / DRIFT_REFERENCE).read_bytes() == reference.read_bytes()
    assert release["drift_reference_sha256"] == sha256_file(reference)


@pytest.mark.usefixtures("candidate")
def test_export_without_reference_warns(tmp_path: Path, monkeypatch, capsys) -> None:
    def missing(_sha256: str) -> Path:
        raise ValueError("no drift reference")

    monkeypatch.setattr(src.release, "verified_reference", missing)
    release = export_model(load_config(), "local", tmp_path / "out")
    assert release["drift_reference_sha256"] is None
    assert not (tmp_path / "out" / DRIFT_REFERENCE).exists()
    assert "without a drift reference" in capsys.readouterr().out


# --- drift job -------------------------------------------------------------------------------


def log_line(version: str = "7", **overrides) -> str:
    row = dict.fromkeys(COLUMNS, 0.0) | {"width": 640, "height": 480, "brightness": 120.0}
    record = {"ts": "t", "logger": "fireguard.predictions", "model_version": version, **row}
    return json.dumps(record | overrides)


def loki(values: list[tuple[int, str]], status: str = "success") -> dict:
    stream = {"stream": {"namespace": "prod"}, "values": [[str(t), line] for t, line in values]}
    return {"status": status, "data": {"resultType": "streams", "result": [stream]}}


def test_parse_streams_keeps_only_this_models_prediction_rows() -> None:
    payload = loki(
        [
            (10, log_line()),
            (11, log_line(version="6")),  # previous model, during a rollout
            (12, "INFO serving.app: Model ready: v7"),  # not JSON
            (13, json.dumps({"logger": "other", "model_version": "7"})),
            (14, log_line(brightness="dark")),  # malformed value
            (15, json.dumps([1, 2])),
        ]
    )
    rows, entries, last = parse_streams(payload, "7", COLUMNS)
    assert entries == 6 and last == 15
    assert rows == [{c: float(json.loads(log_line())[c]) for c in COLUMNS}]


def test_parse_streams_rejects_a_failed_query() -> None:
    with pytest.raises(ValueError, match="status"):
        parse_streams(loki([], status="error"), "7", COLUMNS)


def test_fetch_rows_pages_through_the_loki_limit(monkeypatch) -> None:
    monkeypatch.setattr(drift, "LOKI_PAGE", 3)
    pages = [loki([(1, log_line()), (2, log_line()), (5, log_line())]), loki([(6, log_line())])]
    urls: list[str] = []

    def http_get(url: str) -> dict:
        urls.append(url)
        return pages[len(urls) - 1]

    settings = DriftSettings(selector='{namespace="prod", container="api"}', window_hours=1)
    rows = fetch_rows(settings, "7", COLUMNS, end_ns=3600 * 10**9 + 100, http_get=http_get)
    assert len(rows) == 4 and len(urls) == 2
    assert "start=100&" in urls[0] and "start=6&" in urls[1]
    assert "fireguard.predictions" in urls[0] and "direction=forward" in urls[0]


@pytest.fixture
def model_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "model"
    directory.mkdir()
    rng = np.random.default_rng(0)
    rows = ["{}".format(",".join(COLUMNS))]
    for _ in range(300):
        values = dict.fromkeys(COLUMNS, 0.0) | {
            "width": float(rng.integers(300, 1000)),
            "height": float(rng.integers(300, 800)),
            "brightness": float(rng.normal(110, 20)),
            "contrast": float(rng.normal(50, 10)),
        }
        rows.append(",".join(str(values[c]) for c in COLUMNS))
    reference = directory / DRIFT_REFERENCE
    reference.write_text("\n".join(rows) + "\n", encoding="utf-8")
    write_json(
        directory / RELEASE, {"version": "7", "drift_reference_sha256": sha256_file(reference)}
    )
    return directory


class FakePush:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, gateway: str, **kwargs) -> None:
        self.calls.append({"gateway": gateway, **kwargs})

    def value(self, name: str, **labels: str) -> float | None:
        return self.calls[-1]["registry"].get_sample_value(name, labels)


NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def test_insufficient_data_is_reported_not_judged(model_dir: Path, tmp_path: Path) -> None:
    push = FakePush()
    settings = DriftSettings(model_dir=model_dir, report_dir=tmp_path / "reports", min_rows=10)
    payload = loki([(i, log_line()) for i in range(1, 4)])

    result = drift.run(settings, http_get=lambda url: payload, push=push, now=NOW)

    assert result["status"] == "insufficient_data" and result["rows"] == 3
    assert push.calls[0]["job"] == drift.JOB
    assert push.calls[0]["grouping_key"] == {"namespace": settings.namespace}
    assert push.value("fireguard_drift_insufficient_data") == 1
    assert push.value("fireguard_drift_rows") == 3
    assert push.value("fireguard_drift_info", version="7") == 1
    assert push.value("fireguard_drift_share") is None  # no verdict on too few rows
    assert not (tmp_path / "reports").exists()


def test_reference_mismatch_fails_the_job(model_dir: Path) -> None:
    (model_dir / DRIFT_REFERENCE).write_text("width\n1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        drift.run(
            DriftSettings(model_dir=model_dir), http_get=lambda url: loki([]), push=FakePush()
        )


def test_unknown_columns_fail_the_job(model_dir: Path) -> None:
    settings = DriftSettings(model_dir=model_dir, columns=("width", "nope"))
    with pytest.raises(ValueError, match="nope"):
        drift.run(settings, http_get=lambda url: loki([]), push=FakePush())


def test_settings_from_env() -> None:
    settings = DriftSettings.from_env(
        {
            "FIREGUARD_DRIFT_LOKI_URL": "http://loki:3100/",
            "FIREGUARD_DRIFT_MIN_ROWS": "50",
            "FIREGUARD_DRIFT_COLUMNS": "brightness, contrast",
            "FIREGUARD_DRIFT_WINDOW_HOURS": "6",
        }
    )
    assert settings.loki_url == "http://loki:3100" and settings.min_rows == 50
    assert settings.columns == ("brightness", "contrast") and settings.window_hours == 6


def test_drift_is_detected_and_reported(model_dir: Path, tmp_path: Path) -> None:
    pytest.importorskip("evidently")  # in requirements/test.txt (CI), not in the training venv
    rng = np.random.default_rng(1)
    dark = [
        (i, log_line(brightness=float(rng.normal(30, 5)), contrast=float(rng.normal(10, 3))))
        for i in range(1, 251)
    ]
    reports = tmp_path / "reports"
    reports.mkdir()
    for i in range(3):
        (reports / f"drift-2026010{i}T000000Z-v7.html").write_text("old", encoding="utf-8")
    push = FakePush()
    settings = DriftSettings(
        model_dir=model_dir,
        report_dir=reports,
        min_rows=100,
        keep_reports=2,
        columns=("brightness", "contrast", "n_boxes"),
    )

    result = drift.run(settings, http_get=lambda url: loki(dark), push=push, now=NOW)

    assert result["status"] == "ok" and result["rows"] == 250
    assert result["features"]["brightness"]["drifted"] and result["features"]["contrast"]["drifted"]
    assert result["share"] == pytest.approx(2 / 3) and result["detected"] is True
    assert push.value("fireguard_drift_detected") == 1
    assert push.value("fireguard_drift_share") == pytest.approx(2 / 3)
    assert push.value("fireguard_drift_feature_detected", feature="brightness") == 1
    assert push.value("fireguard_drift_insufficient_data") == 0
    kept = sorted(p.name for p in reports.glob("drift-*.html"))
    assert kept == ["drift-20260102T000000Z-v7.html", "drift-20261206T120000Z-v7.html"]
    assert "<html" in (reports / kept[-1]).read_text(encoding="utf-8").lower()
