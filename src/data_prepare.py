"""Bootstrap data/fireguard from Kaggle (one-off; afterwards the data is versioned by DVC)."""

import random
import shutil
import stat
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .config import resolve_path


def _find_samples(
    source: Path, image_extensions: Iterable[str]
) -> list[tuple[Path, str | None, list[str]]]:
    labels = {path.stem: path for path in source.rglob("*.txt")}
    extensions = {extension.lower() for extension in image_extensions}
    samples = []

    for image in source.rglob("*"):
        if image.suffix.lower() not in extensions:
            continue
        parts = {part.lower() for part in image.parts}
        original_split = next(
            (split for split in ("train", "val", "valid", "test") if split in parts),
            None,
        )
        if original_split == "valid":
            original_split = "val"

        label_file = labels.get(image.stem)
        text = label_file.read_text(encoding="utf-8") if label_file else ""
        samples.append((image, original_split, clean_label_rows(text)))
    return samples


def clean_label_rows(text: str) -> list[str]:
    """Normalize YOLO label rows: clip boxes to the image, drop zero-size boxes.

    The Kaggle export contains 0x0 boxes (annotation mis-clicks), which can
    never be detected and would silently lower recall, and smoke boxes a few
    percent wider than the image, which make Ultralytics discard the whole
    image as corrupt. Rows already valid are kept byte-for-byte.
    """
    rows = []
    for line in text.splitlines():
        values = line.split()
        if len(values) < 5:
            continue
        try:
            x, y, w, h = (float(v) for v in values[1:5])
        except ValueError:
            continue
        if all(0.0 <= v <= 1.0 for v in (x, y, w, h)):
            if w > 0 and h > 0:
                rows.append(" ".join(values[:5]))
            continue
        x1, y1 = max(x - w / 2, 0.0), max(y - h / 2, 0.0)
        x2, y2 = min(x + w / 2, 1.0), min(y + h / 2, 1.0)
        if x2 > x1 and y2 > y1:
            rows.append(
                f"{values[0]} {(x1 + x2) / 2:.6f} {(y1 + y2) / 2:.6f} "
                f"{x2 - x1:.6f} {y2 - y1:.6f}"
            )
    return rows


def clean_labels(dataset_dir: str | Path) -> int:
    """Remove degenerate boxes in place; returns the number of files changed.

    Files are replaced (unlink + write) rather than edited, because DVC links
    workspace files to its read-only cache.
    """
    changed = 0
    for label in sorted(resolve_path(dataset_dir).glob("labels/*/*.txt")):
        text = label.read_text(encoding="utf-8")
        cleaned = "\n".join(clean_label_rows(text))
        if cleaned != "\n".join(line for line in text.splitlines() if line.strip()):
            label.chmod(stat.S_IWRITE | stat.S_IREAD)  # Windows refuses to delete read-only files
            label.unlink()
            label.write_text(cleaned, encoding="utf-8")
            changed += 1
    return changed


def prepare_dataset(
    source: str | Path,
    output_dir: str | Path,
    *,
    use_original_split: bool = True,
    seed: int = 42,
    image_extensions: Iterable[str] = (".jpg", ".jpeg", ".png"),
) -> Path:
    """Copy images and YOLO labels into a normalized train/val/test layout."""
    source_path = Path(source)
    output_path = resolve_path(output_dir)
    samples = _find_samples(source_path, image_extensions)
    random.seed(seed)

    if use_original_split:
        splits = {
            split: [sample for sample in samples if sample[1] == split]
            for split in ("train", "val", "test")
        }
    else:
        random.shuffle(samples)
        total = len(samples)
        splits = {
            "train": samples[: int(0.7 * total)],
            "val": samples[int(0.7 * total) : int(0.9 * total)],
            "test": samples[int(0.9 * total) :],
        }

    if output_path.exists():
        shutil.rmtree(output_path)

    for split, items in splits.items():
        image_dir = output_path / "images" / split
        label_dir = output_path / "labels" / split
        image_dir.mkdir(parents=True, exist_ok=True)
        label_dir.mkdir(parents=True, exist_ok=True)

        for index, (image, _, rows) in enumerate(items):
            filename = f"{index:06d}{image.suffix.lower()}"
            shutil.copy2(image, image_dir / filename)
            (label_dir / f"{index:06d}.txt").write_text(
                "\n".join(rows), encoding="utf-8"
            )

    return output_path


def download_dataset(kaggle_id: str) -> Path:
    """Download a Kaggle dataset, prompting for authentication if required."""
    import kagglehub

    try:
        return Path(kagglehub.dataset_download(kaggle_id))
    except Exception as error:
        print(f"Kaggle authentication required: {error}")
        kagglehub.login()
        return Path(kagglehub.dataset_download(kaggle_id))


def prepare_from_config(config: dict[str, Any]) -> Path:
    dataset = config["dataset"]
    source = download_dataset(dataset["kaggle_id"])
    return prepare_dataset(
        source,
        config["data"]["dir"],
        use_original_split=dataset["use_original_split"],
        seed=dataset["seed"],
        image_extensions=dataset["image_extensions"],
    )
