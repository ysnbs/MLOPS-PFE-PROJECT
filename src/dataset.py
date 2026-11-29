"""Dataset layout (images/<split>, labels/<split>) and YOLO label parsing."""

from pathlib import Path

from .config import resolve_path

SPLITS = ("train", "val", "test")
IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".webp"})


def list_images(directory: str | Path) -> list[Path]:
    """Images directly inside `directory`, sorted by name."""
    return sorted(
        path
        for path in resolve_path(directory).iterdir()
        if path.suffix.lower() in IMAGE_EXTENSIONS
    )


def label_path(data_dir: str | Path, split: str, image: str | Path) -> Path:
    """The YOLO label file that belongs to `image` in `split`."""
    return resolve_path(data_dir) / "labels" / split / f"{Path(image).stem}.txt"


def parse_label_line(line: str) -> tuple[int, float, float, float, float]:
    """Parse `class x y w h`; raises ValueError with the reason when malformed."""
    values = line.split()
    if len(values) != 5:
        raise ValueError(f"expected 5 values, got {len(values)}")
    try:
        class_id = int(values[0])
        x, y, w, h = (float(value) for value in values[1:])
    except ValueError:
        raise ValueError("non-numeric value") from None
    return class_id, x, y, w, h
