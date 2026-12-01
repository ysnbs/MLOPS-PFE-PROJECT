from pathlib import Path

import pytest
import yaml

from src import tuning
from src.config import load_config
from src.tuning import (
    apply_command,
    baseline_params,
    build_subsets,
    score,
    stratified_sample,
    suggest_params,
    tuning_fingerprint,
)

# Class-ordered blocks, as in the real dataset: smoke, then fire, then both, then background.
BLOCKS = {"train": [("0", 40), ("1", 40), ("01", 10), ("", 10)], "val": [("0", 8), ("1", 8)]}


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    for split in ("train", "val", "test"):
        (root / "images" / split).mkdir(parents=True)
        (root / "labels" / split).mkdir(parents=True)
    for split, blocks in {**BLOCKS, "test": [("1", 5)]}.items():
        index = 0
        for classes, count in blocks:
            for _ in range(count):
                name = f"{split}_{index:04d}"
                (root / "images" / split / f"{name}.jpg").write_bytes(b"")
                if classes:  # background images have no label file
                    rows = "".join(f"{c} 0.5 0.5 0.2 0.2\n" for c in classes)
                    (root / "labels" / split / f"{name}.txt").write_text(rows, encoding="utf-8")
                index += 1
    return root


def _groups(root: Path, images: list[Path]) -> set[str]:
    groups = set()
    for image in images:
        label = root / "labels" / "train" / f"{image.stem}.txt"
        text = label.read_text(encoding="utf-8") if label.exists() else ""
        groups.add("".join(sorted({line.split()[0] for line in text.splitlines()})))
    return groups


def test_stratified_sample_is_seeded(data_dir: Path) -> None:
    first = stratified_sample(data_dir, "train", 0.2, seed=1)
    assert first == stratified_sample(data_dir, "train", 0.2, seed=1)
    assert first != stratified_sample(data_dir, "train", 0.2, seed=2)
    assert first == sorted(first)


def test_stratified_sample_covers_every_group_and_is_not_a_prefix(data_dir: Path) -> None:
    sample = stratified_sample(data_dir, "train", 0.2, seed=1)
    assert _groups(data_dir, sample) == {"0", "1", "01", ""}
    assert len(sample) == 8 + 8 + 2 + 2
    prefix = sorted((data_dir / "images" / "train").iterdir())[: len(sample)]
    assert sample != prefix


def test_stratified_sample_refuses_test(data_dir: Path) -> None:
    with pytest.raises(ValueError, match="test"):
        stratified_sample(data_dir, "test", 0.5, seed=1)


def test_build_subsets_never_lists_test(data_dir: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(tuning, "TUNE_DIR", tmp_path / "tune")
    config = {"data": {"dir": str(data_dir), "class_names": {"0": "smoke", "1": "fire"}}}
    settings = {"train_fraction": 0.5, "val_fraction": 0.5, "seed": 3}
    data_yaml = build_subsets(config, settings)

    dataset = yaml.safe_load(data_yaml.read_text(encoding="utf-8"))
    assert "test" not in dataset and dataset["names"] == {0: "smoke", 1: "fire"}
    for split in ("train", "val"):
        listed = [Path(line) for line in Path(dataset[split]).read_text().splitlines()]
        assert listed and all(path.parent == data_dir / "images" / split for path in listed)
        assert all(path.is_absolute() and path.exists() for path in listed)


def test_score_weights_metrics() -> None:
    metrics = {"fire_recall": 0.9, "smoke_recall": 0.5, "map50": 0.7, "fire_precision": 0.1}
    weights = {"fire_recall": 0.4, "smoke_recall": 0.2, "map50": 0.4}
    assert score(metrics, weights) == pytest.approx(0.36 + 0.1 + 0.28)


def test_suggest_params_in_bounds() -> None:
    optuna = pytest.importorskip("optuna")
    space = load_config()["tuning"]["space"]
    for pick in ("low", "high"):
        trial = optuna.trial.FixedTrial({name: spec[pick] for name, spec in space.items()})
        params = suggest_params(trial, space)
        assert params == {name: spec[pick] for name, spec in space.items()}
    study = optuna.create_study(sampler=optuna.samplers.RandomSampler(seed=0))
    for _ in range(20):
        params = suggest_params(study.ask(), space)
        assert all(space[k]["low"] <= v <= space[k]["high"] for k, v in params.items())


def test_suggest_params_respects_log() -> None:
    optuna = pytest.importorskip("optuna")
    space = {"lr0": {"low": 1e-4, "high": 1e-2, "log": True}, "cls": {"low": 0.0, "high": 1.0}}
    study = optuna.create_study(sampler=optuna.samplers.RandomSampler(seed=0))
    for _ in range(3):
        suggest_params(study.ask(), space)
    distributions = study.trials[0].distributions
    assert distributions["lr0"].log and not distributions["cls"].log


def test_fingerprint_tracks_result_settings_only() -> None:
    config = load_config()
    base = tuning_fingerprint(config)
    more_trials = {**config, "tuning": {**config["tuning"], "trials": 999, "study": "other"}}
    assert tuning_fingerprint(more_trials) == base
    space = {**config["tuning"]["space"], "lr0": {"low": 0.001, "high": 0.01}}
    new_space = {**config, "tuning": {**config["tuning"], "space": space}}
    assert tuning_fingerprint(new_space) != base


def test_baseline_params_use_current_training() -> None:
    space = {"lr0": {"low": 0.001, "high": 0.01}, "cls": {"low": 0.3, "high": 1.5}}
    defaults = {"lr0": 0.01, "cls": 0.5}
    assert baseline_params({"lr0": 0.002}, defaults, space) == {"lr0": 0.002, "cls": 0.5}
    assert baseline_params({"lr0": 0.5}, {}, space) == {}  # out of bounds: let Optuna sample


def test_apply_command_adds_missing_training_keys() -> None:
    command = apply_command({"lr0": 0.0012345678, "cls": 0.7}, {"lr0": 0.002})
    assert command == "dvc exp run -S training.lr0=0.00123457 -S ++training.cls=0.7"
