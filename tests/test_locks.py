"""The hash-pinned locks in requirements/ (regenerate with scripts/lock_deps.ps1)."""

import re
from pathlib import Path

import pytest

REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements"
PIN = re.compile(r"^([A-Za-z0-9._-]+)==(\S+)")


def requirements(name: str) -> list[str]:
    """One string per requirement (continuation lines joined, comments/options dropped)."""
    text = (REQUIREMENTS / name).read_text(encoding="utf-8").replace("\\\n", " ")
    return [line.strip() for line in text.splitlines() if line.strip()[:1].isalnum()]


def pins(name: str) -> dict[str, str]:
    return {m[1].lower(): m[2] for line in requirements(name) if (m := PIN.match(line))}


@pytest.mark.parametrize("name", ["serving.txt", "drift.txt", "test.txt"])
def test_every_requirement_is_pinned_with_hashes(name: str) -> None:
    lines = requirements(name)
    assert lines
    assert all(PIN.match(line) and "--hash=sha256:" in line for line in lines)


def test_serving_lock_is_cpu_only() -> None:
    serving = pins("serving.txt")
    assert serving["torch"].endswith("+cpu") and serving["torchvision"].endswith("+cpu")
    assert not [name for name in serving if name.startswith("nvidia-")]
    assert "opencv-python" not in serving and "opencv-python-headless" in serving


def test_test_lock_has_no_heavy_dependencies() -> None:
    test = pins("test.txt")
    assert not {"torch", "torchvision", "ultralytics", "mlflow"} & set(test)
    assert {"pytest", "fastapi", "pillow"} <= set(test)


def test_drift_lock_is_separate_from_the_api() -> None:
    drift, serving = pins("drift.txt"), pins("serving.txt")
    assert "evidently" in drift and "evidently" not in serving  # not in the API image
    assert not {"torch", "torchvision", "ultralytics", "mlflow"} & set(drift)
    assert drift["prometheus-client"] == serving["prometheus-client"]
    assert pins("test.txt")["evidently"] == drift["evidently"]  # CI tests the deployed version
