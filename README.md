
<img width="1386" height="903" alt="Capture d&#39;écran 2026-12-01 201014" src="https://github.com/user-attachments/assets/796c21e3-b8f5-46cb-bebd-514e6e06a626" />


https://github.com/user-attachments/assets/69576592-0527-4d7f-a46a-0cacca44da64

 <img width="1917" height="1078" alt="Capture d&#39;écran 2026-12-10 162330" src="https://github.com/user-attachments/assets/2eaf2cb5-a5a3-48b2-8f7a-ed8ad9351d0b" />
 <img width="595" height="730" alt="Capture d&#39;écran 2026-12-10 161756" src="https://github.com/user-attachments/assets/3bd2beca-053a-4c09-aa0b-29928f763d58" />


# FireGuard

Real-time **fire and smoke detection** from camera images. A YOLO11s object detector
(2 classes: `smoke`, `fire`) is trained and gated by a reproducible DVC + MLflow pipeline,
then served by a FastAPI service with a live camera dashboard, Prometheus metrics and a
data-drift job.

A frame goes in; boxes with a class and a confidence come out, and any box at or above the
operating threshold raises an alert. The use case, dataset and targets are described in
[docs/USE_CASE.md](docs/USE_CASE.md).

## Highlights

- **Reproducible pipeline**: DVC stages `validate_data → train → evaluate → drift_reference → gate`,
  every input hashed in `dvc.lock`; data and weights versioned with DVC.
- **Frozen test set**: every test image and label is fingerprinted
  (`contracts/test_set_manifest.json`); the pipeline fails if one changes or leaks into train/val.
- **Quality gates** before a model can be registered: recall, precision, mAP50, regression
  against the current champion, CPU latency, weights checksum and the model I/O contract.
- **MLflow tracking and model registry**: each run records its git commit and DVC hashes;
  `register` (alias `@candidate`) only accepts a gated model, `promote` sets `@champion`.
- **Optuna tuning** on a seeded stratified train/val subset (never the test split), resumable,
  logged to MLflow.
- **FastAPI serving**: `/health`, `/ready`, `/metadata`, `/predict`, `/metrics`, `/dashboard`;
  optional API key; the served weights are sha256-checked and self-tested against the contract.
- **Live dashboard**: webcam frames sent to `/predict`, boxes and alert banner drawn in the browser.
- **Monitoring**: Prometheus metrics and one privacy-preserving JSON log line per prediction
  (features only, no image, key or IP); a one-command Prometheus + Grafana stack with a
  ready-made dashboard (`monitoring/`).
- **Drift detection**: the model's view of the val split is the reference; an Evidently job
  compares logged production features with it.
- **Hardened container**: hash-locked dependencies, digest-pinned base image, non-root,
  read-only filesystem, Trivy scans of images, Dockerfile and lock files.

## Repository structure

```text
.
├── main.py                 CLI dispatcher (python main.py <command>)
├── dvc.yaml / dvc.lock     DVC pipeline stages and their exact hashes
├── config/config.yaml      single source of parameters and gate thresholds
├── contracts/              model I/O contract, frozen test set manifest
├── data/                   DVC pointer to the dataset + Ultralytics dataset file
├── models/base/            DVC pointer to the pretrained YOLO11s weights
├── reports/                pipeline results (metrics JSON tracked by Git/DVC)
├── src/                    pipeline code (data checks, train, evaluate, gates, registry, tuning…)
├── serving/                FastAPI app, metrics, drift job, dashboard (static/)
├── monitoring/             local Prometheus + Grafana (Docker Compose) and the Grafana dashboard
├── requirements/           hash-locked dependencies for the image and CI
├── requirements.lock       pinned training environment (Windows, CUDA torch)
├── Dockerfile              API image and drift job image
├── scripts/                PowerShell helpers (MLflow, setup, image build, smoke test, locks)
├── tests/                  unit tests (no GPU, no data needed)
├── docs/                   documentation
└── .github/workflows/      CI
```

Every file is described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (French).

## Tech stack

Python 3.13 · Ultralytics YOLO11 · PyTorch · DVC · MLflow · Optuna · FastAPI / uvicorn ·
Pydantic · Prometheus · Grafana · Evidently · Docker · Trivy · GitHub Actions · pytest · ruff ·
vulture.

## Quickstart (Windows, PowerShell)

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.lock          # CUDA torch; see the file header
.\scripts\setup_mlops.ps1 -SkipDvcPull     # C:\mlops: DVC cache/remote, MLflow store, runner venv
.\scripts\start_mlflow.ps1                 # MLflow on http://127.0.0.1:5000 (keep it open)
```

Get the data: `dvc pull` restores it from the DVC remote configured in `.dvc/config` (a local
directory, `C:\mlops\dvc-remote`); on a fresh machine, `python main.py ingest` downloads the
Kaggle dataset instead (then `dvc add data/fireguard`).

```powershell
dvc repro                                 # run the pipeline (only what changed)
python main.py register                   # register a gated candidate in MLflow
python main.py promote <N>                # make version N the champion
```

`python main.py <command>`:

| Command | What it does |
|---|---|
| `ingest` | download the Kaggle dataset into `data/fireguard` (bootstrap) |
| `clean-labels` | clip boxes to the image, drop zero-size/malformed label rows |
| `freeze-test-set` | re-fingerprint the test split (deliberate test set change) |
| `validate-data` | stage: dataset checks + frozen test set verification |
| `train` | stage: train YOLO, log to MLflow, write `models/candidate` |
| `evaluate` | stage: test-set accuracy at the alert threshold + CPU latency |
| `drift-reference` | stage: val-split feature rows of the candidate (drift baseline) |
| `gate` | stage: quality gate; exits non-zero when the model is rejected |
| `register` | register a gated candidate in the MLflow registry |
| `promote VERSION` | point the champion alias at a registered version |
| `infer --source …` | run the candidate (or `--weights`) on an image, directory or video |
| `export-model --ref …` | copy a registered model (`champion`, `candidate`, `N` or `local`) to `build/model` |
| `tune` | Optuna hyperparameter search (`--trials`, `--epochs`, `--study`) |

Full runbook: [docs/PIPELINE.md](docs/PIPELINE.md).

## Run the API and dashboard locally

```powershell
python main.py export-model --ref local        # or champion | candidate | <N>
$env:FIREGUARD_MODEL_DIR = "build\model"
$env:FIREGUARD_API_KEY = "change-me"           # optional; without it auth is off
uvicorn --factory serving.app:create_app --port 8000
```

Open http://127.0.0.1:8000/dashboard (live camera, or upload an image), or call the API:

```powershell
curl.exe -H "X-API-Key: change-me" -F "file=@frame.jpg" http://127.0.0.1:8000/predict
```

Endpoints and settings: [docs/PIPELINE.md](docs/PIPELINE.md#serving-api-fastapi).

## Monitoring with Prometheus and Grafana

With the API running on port 8000, one command starts Prometheus (scrapes `/metrics` every 5 s)
and Grafana with the "FireGuard API" dashboard already loaded:

```powershell
docker compose -f monitoring/docker-compose.yml up -d
```

Then send some images through the dashboard and open http://localhost:3000/d/fireguard-api
(no login): requests/s, `/predict` latency p50/p95/p99, error rate, inference time, alert rate,
detections per class, confidence distribution and input-image brightness/contrast.
Prometheus is at http://localhost:9090. Details: [monitoring/README.md](monitoring/README.md).

## Docker

```powershell
.\scripts\build_image.ps1 -Ref champion        # or candidate | <N> | local (tag "dev")
docker run --rm --read-only --tmpfs /tmp --cap-drop ALL -p 8000:8000 `
    -e FIREGUARD_API_KEY=change-me fireguard-api:v<N>
```

`build_image.ps1` exports the model, builds `fireguard-api:v<N>` with the model baked in,
scans it with Trivy, smoke-tests it read-only, and (when the model has a drift reference)
builds the `fireguard-drift:v<N>` job image. In the container, `/metrics` is on port 9090,
not on the API port.

## Model quality

A model is only registered when every gate passes: **fire recall**, **smoke recall** and
**fire precision** at the operating threshold (`evaluation.confidence`), **mAP50**,
**no regression** against the current champion, **CPU latency p95**, **weights checksum**
and the **I/O contract**. Thresholds live only in `config/config.yaml` under `gates:`; the
reasons for each gate are in [docs/USE_CASE.md](docs/USE_CASE.md).

### Progress so far

Two full trainings of YOLO11s (80 epochs, 14k training images), evaluated on the same frozen
test split (`reports/eval.json`, `reports/latency.json`, `reports/gate.json`):

| Metric (test split, operating threshold) | v1: first training | v2: Optuna-tuned | Change |
|---|---|---|---|
| Fire recall | 0.683 | **0.720** | +0.037 |
| Fire precision | 0.633 | **0.646** | +0.013 |
| Smoke recall | 0.791 | **0.830** | +0.039 |
| Smoke precision | 0.739 | **0.785** | +0.046 |
| mAP50 | 0.764 | **0.789** | +0.025 |

- **Hyperparameter search**: 20 Optuna trials (13 complete, 7 pruned early) on a stratified
  subset raised the search objective from 0.524 to 0.658 (+26 %); the most influential
  parameters were the learning rate and mosaic augmentation (`reports/tuning.json`).
- **Faster training**: the first full training took about 21 h with a single-process data
  loader that starved the GPU; 4 data-loader workers and batch 16 remove that bottleneck
  (6 GB laptop GPU, 4.2 GB peak memory).
- **The gates work as intended**: both models were stopped automatically before registration.
  Smoke recall, fire precision, mAP50, checksum and I/O contract pass; **fire recall** is still
  below its target and **CPU latency p95** (403 ms on a laptop CPU, 1 image at 640 px) above
  its limit.
- **Current model**: v2, the best model so far, was registered by hand as
  `fireguard-detector` v2 and promoted to **`@champion`** so the API, the dashboard and the
  images serve it; the next gated model is checked for regression against it.

Next steps: raise fire recall (most misses are fires labelled as smoke, see the confusion
matrix), tune the operating threshold, and export to ONNX/OpenVINO for faster CPU inference.

## Testing and quality

```powershell
pip install ruff vulture
.\venv\Scripts\ruff.exe check .       # lint (+ ruff format)
.\venv\Scripts\vulture.exe            # dead code
.\venv\Scripts\python.exe -m pytest -q
```

- Unit tests run without a GPU, data or MLflow (fakes for the model and the registry);
  `tests/test_dvc_deps.py` checks that `dvc.yaml` declares every module a stage imports,
  `tests/test_locks.py` that the image locks are CPU-only and fully hashed.
- Dependencies are pinned: `requirements.lock` (training) and hash-locked `requirements/*.txt`
  (image, drift job, tests). The base image is pinned by digest, GitHub Actions by commit SHA.
- Trivy scans the images, the Dockerfile and the lock files; HIGH/CRITICAL fixable
  vulnerabilities fail the build.
- CI (`.github/workflows/`): `ci.yml` (unit tests) and `container.yml` (image build + Trivy)
  on every relevant push/PR, `pr-report.yml` on pull requests; `ml-pipeline.yml` and
  `tune.yml` are manual and need a self-hosted GPU runner.

## Documentation

- [docs/USE_CASE.md](docs/USE_CASE.md): use case, dataset, frozen test set, quality targets
- [docs/PIPELINE.md](docs/PIPELINE.md): runbook (pipeline, registry, tuning, API, image, CI)
- [docs/MONITORING.md](docs/MONITORING.md): metrics, prediction log, drift
- [monitoring/README.md](monitoring/README.md): local Prometheus + Grafana stack and dashboard
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): repository map and module dependencies (French)
