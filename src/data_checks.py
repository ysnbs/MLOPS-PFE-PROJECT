"""Dataset validation and the frozen test set fingerprint.

The test split is frozen: `freeze_test_set` records a SHA-256 for every test
image and label in a git-tracked manifest, and `validate_data` fails if the
split on disk no longer matches it. Changing the test set is therefore an
explicit, reviewable commit instead of a silent side effect of a data update.
"""

import hashlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .config import resolve_path
from .utils import read_json, sha256_file, write_json

SPLITS = ("train", "val", "test")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def check_label_lines(text: str, num_classes: int) -> tuple[Counter, list[str]]:
    """Return per-class instance counts and a list of problems for one label file."""
    counts: Counter = Counter()
    problems = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        values = line.split()
        if len(values) != 5:
            problems.append(f"line {number}: expected 5 values, got {len(values)}")
            continue
        try:
            class_id = int(values[0])
            x, y, w, h = (float(value) for value in values[1:])
        except ValueError:
            problems.append(f"line {number}: non-numeric value")
            continue
        if not 0 <= class_id < num_classes:
            problems.append(f"line {number}: class {class_id} out of range")
        if not all(0.0 <= value <= 1.0 for value in (x, y, w, h)):
            problems.append(f"line {number}: coordinates outside [0, 1]")
        if w <= 0 or h <= 0:
            problems.append(f"line {number}: empty box")
        counts[class_id] += 1
    return counts, problems


def _images(split_dir: Path) -> list[Path]:
    return sorted(p for p in split_dir.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS)


def build_manifest(dataset_dir: str | Path, split: str = "test") -> dict[str, Any]:
    """Fingerprint every image/label pair of a split."""
    root = resolve_path(dataset_dir)

    def fingerprint(image: Path) -> tuple[str, dict[str, str | None]]:
        label = root / "labels" / split / f"{image.stem}.txt"
        return image.name, {
            "image": sha256_file(image),
            "label": sha256_file(label) if label.exists() else None,
        }    

    with ThreadPoolExecutor(max_workers=8) as pool:
        files = dict(pool.map(fingerprint, _images(root / "images" / split)))
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(f"{name}:{files[name]['image']}:{files[name]['label']}\n".encode())
    return {"split": split, "count": len(files), "sha256": digest.hexdigest(), "files": files}


def freeze_test_set(config: dict[str, Any]) -> Path:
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


def validate_data(config: dict[str, Any], report_path: str | Path) -> dict[str, Any]:
    """Run all dataset checks, write a JSON report and raise if any check fails."""
    from PIL import Image

    data_config = config["data"]
    root = resolve_path(data_config["dir"])
    names = {int(key): value for key, value in data_config["class_names"].items()}
    errors: list[str] = []
    report: dict[str, Any] = {"splits": {}}
    hashes: dict[str, set[str]] = {}

    for split in SPLITS:
        image_dir, label_dir = root / "images" / split, root / "labels" / split
        if not image_dir.is_dir() or not label_dir.is_dir():
            errors.append(f"{split}: missing images/ or labels/ directory")
            continue

        images = _images(image_dir)
        counts: Counter = Counter()
        missing_labels = corrupt = background = 0
        bad_labels: list[str] = []
        split_hashes = set()

        def inspect(image: Path) -> tuple[str, bool, Counter | None, list[str]]:
            try:
                with Image.open(image) as handle:
                    handle.verify()
                readable = True
            except Exception:
                readable = False
            label = label_dir / f"{image.stem}.txt"
            if not label.exists():
                return sha256_file(image), readable, None, []
            label_counts, problems = check_label_lines(
                label.read_text(encoding="utf-8"), len(names)
            )
            return sha256_file(image), readable, label_counts, [
                f"{split}/{label.name} {problem}" for problem in problems
            ]

        with ThreadPoolExecutor(max_workers=8) as pool:
            for digest, readable, label_counts, problems in pool.map(inspect, images):
                split_hashes.add(digest)
                corrupt += not readable
                if label_counts is None:
                    missing_labels += 1
                    continue
                counts.update(label_counts)
                background += not label_counts
                bad_labels += problems

        orphan_labels = len(
            {p.stem for p in label_dir.glob("*.txt")} - {p.stem for p in images}
        )
        hashes[split] = split_hashes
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

    test_split = config["evaluation"]["split"]
    if test_split in hashes:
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
            actual = build_manifest(root, test_split)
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
