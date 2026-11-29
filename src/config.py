"""Configuration loading and path resolution."""

from pathlib import Path
from typing import Any

import yaml


ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT_DIR / "config" / "config.yaml"


def load_config(config_path: str | Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load the pipeline configuration from YAML."""
    path = Path(config_path)
    if not path.is_absolute():
        path = ROOT_DIR / path
    with path.open(encoding="utf-8") as file:
        config = yaml.safe_load(file)
    if not isinstance(config, dict):
        raise ValueError(f"Configuration must be a mapping: {path}")
    return config


def resolve_path(value: str | Path) -> Path:
    """Resolve a project-relative path without changing absolute paths."""
    path = Path(value)
    return path if path.is_absolute() else ROOT_DIR / path
