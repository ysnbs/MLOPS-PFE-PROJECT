from pathlib import Path

import pytest
import yaml
from PIL import Image

from src.config import load_config
from src.contract import load_contract
from src.data_checks import build_manifest, check_label_lines, labelled_images, validate_data
from src.data_prepare import clean_label_rows, clean_labels, prepare_dataset
from src.dataset import parse_label_line
from src.paths import MODEL_CARD
from src.utils import int_keys, load_card, read_json, write_json


def test_contract_matches_config() -> None:
    config, contract = load_config(), load_contract()
    assert int_keys(contract["class_names"]) == int_keys(config["data"]["class_names"])
    assert contract["imgsz"] == config["training"]["imgsz"]


def test_parse_label_line_valid() -> None:
    assert parse_label_line(" 1 0.5 0.25 0.1 0.2 ") == (1, 0.5, 0.25, 0.1, 0.2)


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("", "expected 5 values, got 0"),
        ("1 0.5 0.5 0.2", "expected 5 values, got 4"),
        ("1 0.5 0.5 0.2 0.2 0.9", "expected 5 values, got 6"),
        ("fire 0.5 0.5 0.2 0.2", "non-numeric"),
        ("1 0.5 x 0.2 0.2", "non-numeric"),
        ("1.0 0.5 0.5 0.2 0.2", "non-numeric"),
    ],
)
def test_parse_label_line_invalid(line: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        parse_label_line(line)


def test_clean_label_rows_drops_six_value_rows() -> None:
    assert clean_label_rows("0 0.5 0.5 0.2 0.2 0.99\n1 0.5 0.5 0.2 0.2") == ["1 0.5 0.5 0.2 0.2"]


def test_label_checks_do_not_count_invalid_lines() -> None:
    text = "0 0.5 0.5 0.2 0.2\n1 1.5 0.5 0.2 0.2\n1 0.5 0.5 0 0\n7 0.5 0.5 0.2 0.2\n1 0.5"
    counts, problems = check_label_lines(text, 2)
    assert counts == {0: 1} and len(problems) == 4


def test_int_keys() -> None:
    assert int_keys({"0": "smoke", 1: "fire"}) == {0: "smoke", 1: "fire"}


def test_load_card(tmp_path: Path) -> None:
    write_json(tmp_path / MODEL_CARD, {"weights": "model.pt", "sha256": "abc"})
    card, weights = load_card(tmp_path)
    assert card["sha256"] == "abc" and weights == tmp_path / "model.pt"


def test_labelled_images_skips_background_and_invalid(tmp_path: Path) -> None:
    labels = {"a": "", "b": "0 0.5 0.5 0 0", "c": "1 0.5 0.5 0.2 0.2", "d": "0 0.5 0.5 0.2 0.2"}
    (tmp_path / "images" / "test").mkdir(parents=True)
    (tmp_path / "labels" / "test").mkdir(parents=True)
    for stem, text in labels.items():
        (tmp_path / "images" / "test" / f"{stem}.png").write_bytes(b"")
        (tmp_path / "labels" / "test" / f"{stem}.txt").write_text(text)
    (tmp_path / "images" / "test" / "e.jpg").write_bytes(b"")  # no label file

    found = labelled_images(tmp_path, "test", 5)
    assert [p.name for p in found] == ["c.png", "d.png"]
    assert [p.name for p in labelled_images(tmp_path, "test", 1)] == ["c.png"]


def test_config_has_pipeline_sections() -> None:
    config = load_config()
    for section in ("data", "model", "training", "evaluation", "gates", "mlflow"):
        assert section in config
    assert config["data"]["class_names"] == {0: "smoke", 1: "fire"}


def test_dataset_yaml_matches_contract() -> None:
    data = yaml.safe_load(Path("data/fireguard.yaml").read_text())
    contract = yaml.safe_load(Path("contracts/model_contract.yaml").read_text())
    assert data["names"] == contract["class_names"]
    assert not Path(data["path"]).is_absolute()


def test_prepare_dataset_normalizes_layout(tmp_path: Path) -> None:
    source = tmp_path / "source"
    for split in ("train", "val", "test"):
        (source / split).mkdir(parents=True)
    (source / "train" / "fire.jpg").write_bytes(b"image")
    (source / "train" / "fire.txt").write_text("1 0.5 0.5 0.2 0.2")

    output = prepare_dataset(source, tmp_path / "output")

    assert (output / "images" / "train" / "000000.jpg").exists()
    assert (output / "labels" / "train" / "000000.txt").read_text() == "1 0.5 0.5 0.2 0.2"


def test_clean_labels_drops_zero_size_boxes(tmp_path: Path) -> None:
    label = tmp_path / "labels" / "train" / "a.txt"
    label.parent.mkdir(parents=True)
    label.write_text("0 0.5 0.5 0.1 0.1\n0 0.55 0.46 0.0 0.0\n")
    label.chmod(0o444)  # DVC-linked files are read-only

    assert clean_labels(tmp_path) == 1
    assert label.read_text() == "0 0.5 0.5 0.1 0.1"
    assert clean_labels(tmp_path) == 0


def test_clean_label_rows_clips_boxes_wider_than_image() -> None:
    rows = clean_label_rows("0 0.50546875 0.3625 1.0296875 0.7083333333333334")
    _, x, y, w, h = (float(v) for v in rows[0].split())
    assert (x - w / 2, x + w / 2) == pytest.approx((0.0, 1.0), abs=1e-6)
    assert (y - h / 2, y + h / 2) == pytest.approx((0.3625 - 0.354167, 0.3625 + 0.354167), abs=1e-5)
    _, problems = check_label_lines(rows[0], 2)
    assert problems == []


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("1 0.5 0.5 0.2", "expected 5 values"),
        ("7 0.5 0.5 0.2 0.2", "out of range"),
        ("0 1.5 0.5 0.2 0.2", "outside [0, 1]"),
        ("0 0.5 0.5 0 0.2", "empty box"),
        ("x 0.5 0.5 0.2 0.2", "non-numeric"),
    ],
)
def test_label_checks_reject_bad_lines(text: str, problem: str) -> None:
    _, problems = check_label_lines(text, num_classes=2)
    assert problems and problem in problems[0]


def test_label_checks_count_classes() -> None:
    counts, problems = check_label_lines("0 0.5 0.5 0.2 0.2\n1 0.1 0.1 0.1 0.1\n\n", 2)
    assert problems == [] and counts == {0: 1, 1: 1}


def _tiny_dataset(root: Path) -> None:
    for index, split in enumerate(("train", "val", "test")):
        (root / "images" / split).mkdir(parents=True)
        (root / "labels" / split).mkdir(parents=True)
        Image.new("RGB", (8, 8), (index * 80, 0, 0)).save(root / "images" / split / "a.jpg")
        (root / "labels" / split / "a.txt").write_text("0 0.5 0.5 0.2 0.2\n1 0.5 0.5 0.4 0.4")


def _tiny_config(root: Path, manifest: Path) -> dict:
    return {
        "data": {
            "dir": str(root),
            "class_names": {0: "smoke", 1: "fire"},
            "test_manifest": str(manifest),
            "checks": {
                "min_instances_per_class": {"train": 1, "val": 1, "test": 1},
                "max_cross_split_duplicates": 0.0,
            },
        },
        "evaluation": {"split": "test"},
    }


def test_validate_data_passes_then_detects_test_set_change(tmp_path: Path) -> None:
    root, manifest = tmp_path / "ds", tmp_path / "manifest.json"
    _tiny_dataset(root)
    write_json(manifest, build_manifest(root, "test"))
    config = _tiny_config(root, manifest)

    assert validate_data(config, tmp_path / "report.json")["passed"]

    (root / "labels" / "test" / "a.txt").write_text("1 0.5 0.5 0.4 0.4")
    with pytest.raises(ValueError, match="frozen test set changed"):
        validate_data(config, tmp_path / "report.json")
    assert read_json(tmp_path / "report.json")["passed"] is False


def test_validate_data_detects_leakage_and_missing_labels(tmp_path: Path) -> None:
    root, manifest = tmp_path / "ds", tmp_path / "manifest.json"
    _tiny_dataset(root)
    test_image = root / "images" / "test" / "a.jpg"
    (root / "images" / "train" / "copy.jpg").write_bytes(test_image.read_bytes())
    write_json(manifest, build_manifest(root, "test"))

    with pytest.raises(ValueError) as error:
        validate_data(_tiny_config(root, manifest), tmp_path / "report.json")
    assert "also appear in train/val" in str(error.value)
    assert "without a label file" in str(error.value)
