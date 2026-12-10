# FireGuard ML pipeline: runbook

```
data/fireguard (DVC) ─┐
                      ├─ validate_data ─ train ─ evaluate ─ gate ─► register (MLflow @candidate)
yolo11s.pt (DVC) ─────┘                    │  └─ drift_reference ──┘ (reference joins the version)
                                    MLflow run          exit 1 = model rejected
```

| Piece | Where |
|---|---|
| Pipeline definition | `dvc.yaml` (stages), `dvc.lock` (exact hashes of the last run) |
| Parameters and gate thresholds | `config/config.yaml` |
| Data and model storage | `C:\mlops\dvc-cache` (shared cache), `C:\mlops\dvc-remote` (remote) |
| Experiment tracking + registry | MLflow at http://127.0.0.1:5000, data in `C:\mlops\mlflow` |
| Frozen test set fingerprint | `contracts/test_set_manifest.json` |
| Model I/O contract | `contracts/model_contract.yaml` |
| Pinned dependencies | `requirements.lock` (training), `requirements/*.txt` (image, CI) |

## Daily use

```powershell
.\scripts\setup_mlops.ps1           # once: C:\mlops (DVC cache/remote, MLflow store, venv)
.\scripts\start_mlflow.ps1          # terminal 1, keep open
.\venv\Scripts\Activate.ps1         # terminal 2
dvc pull                            # data, base weights, last trained model
dvc repro                           # runs only what changed
dvc push                            # back up data/models to the remote
```

Stage by stage: `python main.py validate-data | train | evaluate | drift-reference | gate | register`.
`python main.py --help` lists every command.

Quick experiment without touching `config/config.yaml`:

```powershell
dvc exp run -S training.epochs=1   # ~10 min, will fail the gate
dvc exp show
```

Do not shrink the data with `training.fraction`: Ultralytics keeps the first N
files, and the dataset is stored in class-ordered blocks, so a small fraction
trains on background images only. Use a seeded stratified sample (as tuning does).

## Stages

| Stage | Module | Output |
|---|---|---|
| `validate_data` | `src/data_checks.py` | `reports/data_validation.json`: label/image checks, per-class counts, train/val/test leakage, frozen test set fingerprint |
| `train` | `src/train.py` | `models/candidate/` (weights + `model_card.json` with sha256, lineage), `reports/train.json`, MLflow run |
| `evaluate` | `src/evaluate.py` | `reports/eval.json` (precision/recall/AP per class at `evaluation.confidence`), `reports/latency.json` (CPU latency) |
| `drift_reference` | `src/drift_reference.py` | `reports/drift_reference.csv` + `.json` (see below) |
| `gate` | `src/gates.py` | `reports/gate.json`, MLflow tag `gate=passed\|failed`, exit 1 on rejection |

`register` and `promote` are deliberately not DVC stages: reproducing an old
commit must never change the registry.

## Frozen test set

The `test` split is frozen: `validate_data` recomputes the SHA-256 of every test
image and label and fails if anything differs from `contracts/test_set_manifest.json`.
All gates are measured on this split only; it is never used for training or tuning.
Details and rationale: [USE_CASE.md](USE_CASE.md#frozen-test-set).

## Quality gate

`python main.py gate` writes `reports/gate.json`, tags the MLflow run
`gate=passed|failed` and exits with code 1 when any check fails, which stops
`dvc repro` before registration. Checks: fire recall, smoke recall and fire
precision at the operating threshold, mAP50, regression against the current
`@champion`, CPU latency p95, weights checksum and the I/O contract.
Thresholds: `gates:` in `config/config.yaml`; why each gate exists: [USE_CASE.md](USE_CASE.md).

## Registry

```powershell
python main.py register        # gated candidate -> fireguard-detector vN, alias @candidate
python main.py promote 3       # fireguard-detector v3 -> @champion
```

`register` refuses to run unless `reports/gate.json` passed, the weights still
match its checksum and the drift reference was built for the same weights. It
copies the reference with the model and tags the version (`sha256`,
`operating_threshold`, `git_commit`, `drift_reference_sha256`). The `@champion`
is the reference for the regression gate.

## Drift reference stage

`drift_reference` (after `train`) runs the candidate on every **val** image (never the test
split) at `evaluation.confidence` and writes the features the API logs per prediction
(`src/features.py`): `reports/drift_reference.csv` (DVC output) and
`reports/drift_reference.json` (uncached output committed to Git, not a DVC metric: model and
CSV sha256, rows, column means). It re-runs when the candidate, the val images,
`evaluation.confidence`, `model.device` or the code change. See
[MONITORING.md](MONITORING.md#drift) for the drift job that uses it.

## Reproducing any past model

Every MLflow training run records `git_commit` and one `dvc_md5.<path>` tag
per DVC input. In MLflow, open the run (or the registered version, which
links to it), then:

```powershell
git checkout <git_commit>
pip install -r requirements.lock
dvc pull                 # exact data, base weights and the trained model
dvc repro --force train  # retrain from the same inputs
```

`dvc pull` alone restores the exact trained weights (byte-identical, checksum
in `models/candidate/model_card.json`). Retraining uses the same data, code,
params and seed with `deterministic: true`; on the same GPU and driver the
metrics match, while a different GPU or CUDA version can shift them slightly
because some CUDA kernels are not bit-reproducible.

## Changing the data

```powershell
# edit/add files under data/fireguard, then
python main.py clean-labels        # clip boxes, drop zero-size/malformed rows
dvc add data/fireguard
git add data/fireguard.dvc
```

If the test split changed on purpose, re-freeze it and commit the manifest
together with the data (otherwise `validate_data` fails):

```powershell
python main.py freeze-test-set      # rewrites contracts/test_set_manifest.json
git add contracts/test_set_manifest.json data/fireguard.dvc
git commit -m "data: new frozen test set (reason...)"
```

Metrics from before and after such a commit are not comparable; say so in the
commit message.

## Hyperparameter tuning (Optuna)

```powershell
python main.py tune                       # config tuning: trials x epochs (~8 h)
python main.py tune --trials 2 --epochs 1 --study smoke   # quick check only
python main.py tune --trials 0            # rewrite reports/tuning.json from the stored study
```

It can also be started by hand from GitHub (Actions -> tune -> Run workflow, optional
`trials`/`epochs` inputs) on a self-hosted GPU runner; there is no commit-message trigger.

- Searches the `tuning.space` hyperparameters on a **seeded stratified sample**
  (`train_fraction` / `val_fraction`, per class group fire/smoke/both/background)
  of train and val. The test split is never read. Ultralytics `fraction` is not
  used (it would take a class-ordered prefix).
- Objective: `tuning.objective` weights over fire recall, smoke recall (at
  `evaluation.confidence`, as the gate measures them) and mAP50 on the val subset.
  Trial 0 is the current `training:` values (baseline); weak trials are pruned
  by a median pruner.
- The study lives in `tuning.storage` (SQLite, `FIREGUARD_OPTUNA_STORAGE` overrides),
  so an interrupted run resumes with the same command. A study refuses to resume if the
  training base, search space or subset settings changed (fingerprint): use a new `--study` name.
- MLflow experiment `fireguard-tuning`: one parent run, one nested run per trial.
- Output `reports/tuning.json`: baseline, best params/metrics, parameter
  importances (fANOVA) and the command to apply the best values.

**Apply the result** with a full training run (scores from short subset trials
transfer imperfectly, so the gate decides):

```powershell
dvc exp run -S training.lr0=0.0011 -S ++training.cls=0.9 ...   # copy apply_command
```

`++` is needed for keys not yet present under `training:`. Tuning is deliberately
**not a DVC stage**: it explores, with an external SQLite study, and must never change
the pipeline by itself; the chosen values enter `training:` through a reviewed commit.

## Serving API (FastAPI)

`serving/` is a FastAPI app (`uvicorn --factory serving.app:create_app`, port 8000):

| Endpoint | Purpose |
|---|---|
| `GET /health` | liveness, always 200 |
| `GET /ready` | 200 once the model is loaded, its sha256 matches `release.json` and the model card, and the contract self-test passed; otherwise 503 with the problems |
| `GET /metadata` | model version, sha256, MLflow run, git commit, classes, alert threshold, `auth_required` |
| `POST /predict` | multipart `file` (JPEG/PNG/WEBP/BMP, max 10 MiB / 40 MP): boxes + `alert` (any box at or above the registered `operating_threshold`). 413 too large, 415 not an image, 400 corrupt, 503 not ready |
| `GET /dashboard` | live camera page (static; it asks for the API key) |
| `GET /metrics` | Prometheus metrics, no key, not in the OpenAPI schema; on `FIREGUARD_METRICS_PORT` when set (9090 in the image), otherwise on the API port. See [MONITORING.md](MONITORING.md) |

Run it locally on an exported model:

```powershell
python main.py export-model --ref local      # or champion | candidate | <N>  -> build/model
$env:FIREGUARD_MODEL_DIR = "build\model"
uvicorn --factory serving.app:create_app --port 8000
# http://127.0.0.1:8000/dashboard, http://127.0.0.1:8000/docs
```

`export-model` copies the weights, model card and drift reference to `build/model` and
writes `release.json` (the facts `/metadata` serves). Registry models are downloaded
from MLflow and their sha256 is checked against the registry tag and the card.

Settings (environment): `FIREGUARD_MODEL_DIR` (default `/opt/model`), `FIREGUARD_CONTRACT`,
`FIREGUARD_MAX_UPLOAD_BYTES`, `FIREGUARD_MAX_PIXELS`, `FIREGUARD_TORCH_THREADS` (2),
`FIREGUARD_METRICS_PORT` (unset: `/metrics` on the API port),
`FIREGUARD_API_KEY` or `FIREGUARD_API_KEY_FILE` (file wins).

**API key:** when a key is set, `/metadata` and `/predict` require the header
`X-API-Key` (constant-time check) and answer 401 otherwise; `/health` and `/ready`
stay open for health checks. No key = auth off (local use and smoke tests). If
`FIREGUARD_API_KEY_FILE` points to a missing or empty file the service refuses to
start, so a broken secret mount never yields an open API.

**Live dashboard:** open `/dashboard`, enter the API key (if any) and press Start.
The browser opens the webcam, sends one frame at a time (JPEG, long side ≤ 640)
to `/predict`, and draws the boxes (fire red, smoke amber), the ALERT banner,
model version, threshold, inference time, FPS and a log of recent alerts. An
image upload works without a camera. The camera runs in the browser, which requires
a secure context: `localhost` and `127.0.0.1` qualify; other hosts need HTTPS. The page
is plain HTML/JS with no CDN, served with a strict Content-Security-Policy; the key
stays in `sessionStorage`.

## Container image

The model is **baked into the image** and the tag is the registry version:

```powershell
.\scripts\build_image.ps1 -Ref champion   # or candidate | <N> | local (-> tag "dev")
docker run --rm --read-only --tmpfs /tmp --cap-drop ALL -p 8000:8000 fireguard-api:v<N>
```

`build_image.ps1` runs `python main.py export-model --ref ...`, builds
`fireguard-api:v<N>` (`docker build --target model`), scans it with Trivy, and
smoke-tests it read-only with `scripts/smoke_test_container.ps1` (readiness, a real
fire prediction, served sha256, upload limits, `/metrics`; `-ApiKey` also checks auth).
When the export carries a drift reference it also builds, scans and checks
`fireguard-drift:v<N>` (`--target drift`: Evidently, no torch, never in the API image).
Any failure deletes the tags. Version tags are immutable: rebuilding an existing `v<N>`
is refused; only `dev` can be overwritten.

Dockerfile targets: `base` (API without a model, `/ready` = 503), `model`,
`drift-base` (drift job without a reference, fails cleanly), `drift`. The images run
as a non-root user, with no runtime installs, and work with a read-only root filesystem.

## Dependency locks

| File | For | How |
|---|---|---|
| `requirements/serving.txt` | the API image (Linux, CPU torch, headless OpenCV) | `uv pip compile` with `--generate-hashes`; installed with `--require-hashes --no-deps` |
| `requirements/drift.txt` | the drift job image (Evidently, `pandas<3`, no torch) | same as serving.txt |
| `requirements/test.txt` | unit tests in CI (no torch; Evidently for the drift tests) | same, `--universal` |
| `requirements.lock` | the training venv (Windows, CUDA torch; no Evidently: the drift tests that need it are skipped there and run in CI) | `pip freeze`; bump a flagged pin in place, then `pip install -r` + `pip check` |

Regenerate the hashed locks with `.\scripts\lock_deps.ps1` after editing a
`requirements/*.in` file; `tests/test_locks.py` checks they stay CPU-only and fully hashed.
The base image is pinned by digest in the `Dockerfile`; bump the digest
deliberately (and re-run Trivy) rather than using a moving tag.

## Trivy policy

Trivy runs on the images (`--scanners vuln`), the Dockerfile (`config`) and the
locks (`fs`: `requirements/*.txt` and the training `requirements.lock`), failing on
**HIGH/CRITICAL vulnerabilities that have a fix**. The fix is always to bump the pin
or the base digest. Only when no fix exists or the code path is unreachable may an
entry go in `.trivyignore.yaml`, with an `id`, a `statement` explaining why, and an
`expired_at` at most 90 days ahead.

## CI workflows

| Workflow | Trigger | Runner | What it does |
|---|---|---|---|
| `ci.yml` | every push and PR | GitHub-hosted | unit tests from the hash-pinned `requirements/test.txt` |
| `container.yml` | push/PR touching the image, its code or the locks | GitHub-hosted | Trivy on the Dockerfile and the locks; builds `base` and `drift-base`, scans them, checks `/health`, `/ready` = 503 and the metrics port, and that the drift job fails cleanly without a reference |
| `pr-report.yml` | PR to `main` opened/reopened | GitHub-hosted | posts `reports/pr_report.md` (already committed on the branch) as a PR comment; runs no training code |
| `ml-pipeline.yml` | manual (`workflow_dispatch`) | self-hosted Windows GPU runner | on `yassine`: `dvc pull`, `dvc repro`, `dvc push`, commit `dvc.lock` + `reports/`, `quality-gate` status, PR comment; on `main`: re-check the gate and `register` |
| `tune.yml` | manual (`workflow_dispatch`, inputs `trials`, `epochs`) | self-hosted Windows GPU runner | runs the Optuna study and commits `reports/tuning.json` |

All actions are pinned by commit SHA. The two GPU workflows need a self-hosted runner
labelled `gpu` with `scripts/setup_mlops.ps1` applied and the MLflow server running;
never attach a self-hosted runner to a public repository. Without such a runner, run the
same steps locally (`dvc repro`, `python main.py register`, `python main.py tune`).
