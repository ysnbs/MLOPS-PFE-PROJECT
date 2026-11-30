"""Small helpers shared by the pipeline stages."""

import hashlib
import json
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from .config import ROOT_DIR, resolve_path
from .paths import MODEL_CARD


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for chunk in iter(lambda: file.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: str | Path, data: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Always LF: DVC hashes raw bytes and Git stores LF, so CRLF on Windows would make
    # every fresh checkout see the reports as modified and re-run the stage.
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    target.write_text(text, encoding="utf-8", newline="\n")
    return target


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def collect_plots(source_dir: str | Path, names: tuple[str, ...], target_dir: Path) -> Path:
    """Copy the named plot files that exist in `source_dir` into a fresh `target_dir`."""
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True)
    for name in names:
        if (Path(source_dir) / name).exists():
            shutil.copy2(Path(source_dir) / name, target_dir / name)
    return target_dir


def int_keys(mapping: Mapping[Any, str]) -> dict[int, str]:
    """Class-name mapping with int keys (YAML/JSON may give strings)."""
    return {int(key): value for key, value in mapping.items()}


def load_card(model_dir: str | Path) -> tuple[dict[str, Any], Path]:
    """The model card of a model directory and the path of the weights it describes."""
    directory = resolve_path(model_dir)
    card = read_json(directory / MODEL_CARD)
    return card, directory / card["weights"]


def git_info() -> dict[str, Any]:
    """Commit and dirty flag of the working tree (empty values outside git)."""

    def run(*args: str) -> str:
        try:
            return subprocess.run(
                ["git", *args], cwd=ROOT_DIR, capture_output=True, text=True, check=True
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return ""

    return {
        "commit": run("rev-parse", "HEAD"),
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(run("status", "--porcelain", "--untracked-files=no")),
    }


def dvc_hashes() -> dict[str, str]:
    """md5 of every DVC-tracked input (`*.dvc` files), keyed by tracked path."""
    hashes = {}
    for dvc_file in sorted(ROOT_DIR.rglob("*.dvc")):
        if any(part in {"venv", ".dvc", ".git"} for part in dvc_file.parts):
            continue
        content = yaml.safe_load(dvc_file.read_text(encoding="utf-8")) or {}
        for out in content.get("outs", []):
            tracked = (dvc_file.parent / out["path"]).relative_to(ROOT_DIR).as_posix()
            hashes[tracked] = out.get("md5", "")
    return hashes
