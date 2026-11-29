"""Dataset validation and the frozen test set fingerprint.

The test split is frozen: `freeze_test_set` records a SHA-256 for every test
image and label in a git-tracked manifest, and `validate_data` fails if the
split on disk no longer matches it. Changing the test set is therefore an
explicit, reviewable commit instead of a silent side effect of a data update.
"""

import hashlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from .config import resolve_path
from .dataset import SPLITS, label_path, list_images, parse_label_line
from .paths import DATA_VALIDATION_REPORT
from .utils import int_keys, read_json, sha256_file, write_json

MAX_WORKERS = 8


def _box_problems(
    box: tuple[int, float, float, float, float], num_classes: int | None = None
) -> list[str]:
    class_id, x, y, w, h = box
    problems = []
    if num_classes is not None and not 0 <= class_id < num_classes:
        problems.append(f"class {class_id} out of range")
    if not all(0.0 <= value <= 1.0 for value in (x, y, w, h)):
        problems.append("coordinates outside [0, 1]")
    if w <= 0 or h <= 0:
        problems.append("empty box")
    return problems


def check_label_lines(text: str, num_classes: int) -> tuple[Counter, list[str]]:
    """Per-class counts of the valid boxes and a list of problems for one label file."""
    counts: Counter = Counter()
    problems = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            box = parse_label_line(line)
        except ValueError as error:
            problems.append(f"line {number}: {error}")
            continue
        line_problems = _box_problems(box, num_classes)
        problems += [f"line {number}: {problem}" for problem in line_problems]
        if not line_problems:
            counts[box[0]] += 1
    return counts, problems


def labelled_images(
    data_dir: str | Path, split: str, n: int, class_id: int | None = None
) -> list[Path]:
    """The first `n` images of `split` with at least one valid box (of `class_id`, if given)."""
    root = resolve_path(data_dir)
    found = []
    for image in list_images(root / "images" / split):
        label = label_path(root, split, image)
        if not label.exists():
            continue
        for line in label.read_text(encoding="utf-8").splitlines():
            try:
                box = parse_label_line(line)
            except ValueError:
                continue
            if not _box_problems(box) and class_id in (None, box[0]):
                found.append(image)
                break
        if len(found) == n:
            break
    return found


@dataclass(frozen=True)
class _ImageCheck:
    name: str
    image_sha256: str
    label_sha256: str | None  # None: no label file
    readable: bool
    counts: Counter
    problems: list[str]


def _check_image(image: Path, root: Path, split: str, num_classes: int) -> _ImageCheck:
    from PIL import Image

    try:
        with Image.open(image) as handle:
            handle.verify()
        readable = True
    except Exception:
        readable = False
    label = label_path(root, split, image)
    if not label.exists():
        return _ImageCheck(image.name, sha256_file(image), None, readable, Counter(), [])
    content = label.read_bytes()
    counts, problems = check_label_lines(content.decode("utf-8"), num_classes)
    return _ImageCheck(
        image.name,
        sha256_file(image),
        hashlib.sha256(content).hexdigest(),
        readable,
        counts,
        [f"{split}/{label.name} {problem}" for problem in problems],
    )


def _manifest(split: str, files: dict[str, dict[str, str | None]]) -> dict[str, Any]:
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(f"{name}:{files[name]['image']}:{files[name]['label']}\n".encode())
    return {"split": split, "count": len(files), "sha256": digest.hexdigest(), "files": files}


def _manifest_from_checks(split: str, checks: list[_ImageCheck]) -> dict[str, Any]:
    files = {c.name: {"image": c.image_sha256, "label": c.label_sha256} for c in checks}
    return _manifest(split, files)


def build_manifest(dataset_dir: str | Path, split: str = "test") -> dict[str, Any]:
    """Fingerprint every image/label pair of a split."""
    root = resolve_path(dataset_dir)

    def fingerprint(image: Path) -> tuple[str, dict[str, str | None]]:
        label = label_path(root, split, image)
        return image.name, {
            "image": sha256_file(image),
            "label": sha256_file(label) if label.exists() else None,
        }

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        files = dict(pool.map(fingerprint, list_images(root / "images" / split)))
    return _manifest(split, files)


def freeze_test_set(config: dict[str, Any]) -> Path:
    """Re-fingerprint the evaluation split and overwrite the frozen manifest.

    Only for a deliberate test set change; commit the new manifest together with
    the data (see docs/PIPELINE.md).
    """
    manifest = build_manifest(config["data"]["dir"], config["evaluation"]["split"])
    path = write_json(resolve_path(config["data"]["test_manifest"]), manifest)
    print(f"Frozen {manifest['count']} test images, sha256={manifest['sha256']}")
    return path


def _compare_manifest(expected: dict, actual: dict) -> list[str]:
    if expected["sha256"] == actual["sha256"]:
        return []
    expected_files, actual_files = expected["files"], actual["files"]
    missing = sorted(set(expected_files) - set(actual_files))
    added = sorted(set(actual_files) - set(expected_files))
    changed = sorted(
        name
        for name in set(expected_files) & set(actual_files)
        if expected_files[name] != actual_files[name]
    )
    return [
        f"frozen test set changed: {len(missing)} missing, {len(added)} added, "
        f"{len(changed)} modified (e.g. {(missing + added + changed)[:5]}). "
        "If this is intentional, run `python main.py freeze-test-set` and commit the manifest."
    ]


def validate_data(
    config: dict[str, Any], report_path: str | Path = DATA_VALIDATION_REPORT
) -> dict[str, Any]:
    """Run all dataset checks, write a JSON report and raise if any check fails."""
    data_config = config["data"]
    root = resolve_path(data_config["dir"])
    names = int_keys(data_config["class_names"])
    test_split = config["evaluation"]["split"]
    errors: list[str] = []
    report: dict[str, Any] = {"splits": {}}
    hashes: dict[str, set[str]] = {}
    test_checks: list[_ImageCheck] | None = None

    for split in SPLITS:
        image_dir, label_dir = root / "images" / split, root / "labels" / split
        if not image_dir.is_dir() or not label_dir.is_dir():
            errors.append(f"{split}: missing images/ or labels/ directory")
            continue

        images = list_images(image_dir)
        check = partial(_check_image, root=root, split=split, num_classes=len(names))
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            checks = list(pool.map(check, images))
        if split == test_split:
            test_checks = checks

        counts: Counter = Counter()
        missing_labels = corrupt = background = 0
        bad_labels: list[str] = []
        for result in checks:
            corrupt += not result.readable
            if result.label_sha256 is None:
                missing_labels += 1
                continue
            counts.update(result.counts)
            background += not result.counts
            bad_labels += result.problems

        orphan_labels = len({p.stem for p in label_dir.glob("*.txt")} - {p.stem for p in images})
        hashes[split] = {result.image_sha256 for result in checks}
        instances = {names[class_id]: counts.get(class_id, 0) for class_id in names}
        report["splits"][split] = {
            "images": len(images),
            "background_images": background,
            "instances": instances,
            "missing_labels": missing_labels,
            "orphan_labels": orphan_labels,
            "corrupt_images": corrupt,
            "invalid_label_lines": len(bad_labels),
        }

        if not images:
            errors.append(f"{split}: no images")
        if missing_labels:
            errors.append(f"{split}: {missing_labels} images without a label file")
        if corrupt:
            errors.append(f"{split}: {corrupt} unreadable images")
        if bad_labels:
            errors.append(f"{split}: {len(bad_labels)} invalid label lines, e.g. {bad_labels[:3]}")
        minimum = data_config["checks"]["min_instances_per_class"][split]
        for name, count in instances.items():
            if count < minimum:
                errors.append(f"{split}: only {count} '{name}' boxes (minimum {minimum})")

    if test_checks is not None:
        others = set().union(*(hashes[s] for s in SPLITS if s != test_split and s in hashes))
        leaked = len(hashes[test_split] & others)
        share = leaked / max(len(hashes[test_split]), 1)
        report["test_images_also_in_train_or_val"] = leaked
        limit = data_config["checks"]["max_cross_split_duplicates"]
        if share > limit:
            errors.append(
                f"{leaked} test images ({share:.1%}) also appear in train/val (limit {limit:.1%})"
            )

        manifest_path = resolve_path(data_config["test_manifest"])
        if manifest_path.exists():
            actual = _manifest_from_checks(test_split, test_checks)
            report["test_set_sha256"] = actual["sha256"]
            errors += _compare_manifest(read_json(manifest_path), actual)
        else:
            errors.append(
                f"no frozen test manifest at {manifest_path}; run `python main.py freeze-test-set`"
            )

    report["passed"] = not errors
    report["errors"] = errors
    write_json(report_path, report)
    if errors:
        raise ValueError("Data validation failed:\n- " + "\n- ".join(errors))
    return report
