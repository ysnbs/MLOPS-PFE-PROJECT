# FireGuard: rules for working in this repo

Fire/smoke detector (YOLO) with a DVC + MLflow pipeline. Windows, PowerShell, venv in `venv/`.

## Before editing
- Read the file you change **and its callers** (Grep, or LSP find-references) before editing.
  Never remove or rename a function without checking every use.
- Reuse what exists instead of re-writing it:
  `src/paths.py` (all file paths), `src/config.py` (`load_config`, `resolve_path`),
  `src/utils.py` (hashing, JSON, `int_keys`, `load_card`), `src/tracking.py` (MLflow connect/resume),
  `src/dataset.py` (splits, image listing, label parsing), `src/contract.py` (model I/O contract).
- No hard-coded paths, class ids or `"best.pt"`: take them from `src/paths.py`, the model card or config.

## Clean code
- No unused imports, variables, functions or parameters. A hook runs `ruff check --fix` + `ruff format`
  after each edit; fix whatever it reports.
- Before saying work is done, run:
  `venv\Scripts\ruff.exe check .`, `venv\Scripts\vulture.exe`, `venv\Scripts\python.exe -m pytest -q`.

## Pipeline invariants
- Never modify `data/fireguard/images/test` or `labels/test` (frozen; see `docs/PIPELINE.md`).
- Never use Ultralytics `fraction` to build subsets: it keeps the first N files, and the data is
  stored in class-ordered blocks. Use a seeded stratified sample.
- `dvc.yaml` deps must list every `src/*.py` a stage imports (guarded by `tests/test_dvc_deps.py`).
  `main.py` is a dispatcher and is deliberately **not** a DVC dependency.
- Gate thresholds live only in `config/config.yaml` (`gates:`); docs refer to the keys, not the numbers.

## Git
- Commits use the user's identity, with no Co-Authored-By lines or other Claude attribution.
- Never commit data, weights, `venv/`, `runs/` or secrets; data goes through DVC.
