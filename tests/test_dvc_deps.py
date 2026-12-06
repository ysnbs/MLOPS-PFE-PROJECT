"""dvc.yaml must list every src/*.py a stage imports, or code changes would not re-run it."""

import ast
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
STAGE_ENTRY = {
    "validate_data": "data_checks",
    "train": "train",
    "evaluate": "evaluate",
    "gate": "gates",
    "drift_reference": "drift_reference",
}


def _imported_src_modules(module: str) -> set[str]:
    """Names of src modules imported anywhere in `module` (incl. inside functions)."""
    tree = ast.parse((SRC / f"{module}.py").read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level == 1 and node.module:  # from .x import y
                found.add(node.module.split(".")[0])
            elif node.level == 1:  # from . import x
                found.update(alias.name for alias in node.names)
            elif node.module and node.module.startswith("src."):  # from src.x import y
                found.add(node.module.split(".")[1])
            elif node.module == "src":  # from src import x
                found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("src."):  # import src.x
                    found.add(alias.name.split(".")[1])
    return {name for name in found if (SRC / f"{name}.py").exists()}


def _reachable(entry: str) -> set[str]:
    seen, todo = set(), [entry]
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        seen.add(module)
        todo += _imported_src_modules(module)
    return seen


@pytest.mark.parametrize(("stage", "entry"), sorted(STAGE_ENTRY.items()))
def test_stage_deps_cover_imported_modules(stage: str, entry: str) -> None:
    stages = yaml.safe_load((ROOT / "dvc.yaml").read_text(encoding="utf-8"))["stages"]
    deps = set(stages[stage]["deps"])
    missing = sorted(f"src/{m}.py" for m in _reachable(entry) if f"src/{m}.py" not in deps)
    assert not missing, f"dvc.yaml stage {stage!r} is missing deps {missing}"


def test_main_is_not_a_dependency() -> None:
    stages = yaml.safe_load((ROOT / "dvc.yaml").read_text(encoding="utf-8"))["stages"]
    assert all("main.py" not in stage.get("deps", []) for stage in stages.values())
