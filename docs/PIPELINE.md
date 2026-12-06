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
| Pinned dependencies | `requirements.lock` |

## Daily use

```powershell
.\scripts\start_mlflow.ps1          # terminal 1, keep open
.\venv\Scripts\Activate.ps1         # terminal 2
dvc repro                           # runs only what changed
dvc push                            # back up data/models to the remote
```

Stage by stage: `python main.py validate-data | train | evaluate | drift-reference | gate | register`.

## Drift reference stage

`drift_reference` (after `train`) runs the candidate on every **val** image (never the test
split) at `evaluation.confidence` and writes the features the API logs per prediction
(`src/features.py`): `reports/drift_reference.csv` (DVC output) and
`reports/drift_reference.json` (uncached out committed to Git, not a DVC metric: model and
CSV sha256, rows, column means). One GPU pass over val (~3 100 images, a few minutes); it re-runs when the candidate, the val images,
`evaluation.confidence`, `model.device` or the code change. `register` refuses a candidate
whose reference was built for other weights and ships the CSV with the registered version;
the drift job in the cluster compares production with it. See
[MONITORING.md](MONITORING.md) "Drift workflow".

Quick experiment without touching `config/config.yaml`:

```powershell
dvc exp run -S training.epochs=1   # ~10 min, will fail the gate
dvc exp show
```

Do not shrink the data with `training.fraction`: Ultralytics keeps the first N
files, and the dataset is stored in class-ordered blocks, so a small fraction
trains on background images only.

## Quality gate

`python main.py gate` writes `reports/gate.json`, tags the MLflow run
`gate=passed|failed` and exits with code 1 when any check fails, which stops
`dvc repro` and the CI job before registration. `register` refuses to run
unless `reports/gate.json` passed and the weights still match its checksum.
Thresholds: `gates:` in `config/config.yaml`; why each gate exists: `docs/USE_CASE.md`.

A model becomes the reference for regression checks when promoted:

```powershell
python main.py promote 3       # fireguard-detector v3 -> @champion
```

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
(about 0.01 mAP) because some CUDA kernels are not bit-reproducible.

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

## CI: branch flow and self-hosted GPU runner

Work happens on the `yassine` branch; `main` only receives reviewed merges.

| Event | Workflow | What happens |
|---|---|---|
| any push / PR | `ci.yml` (GitHub cloud) | unit tests |
| push to `yassine` | `ml-pipeline.yml` (this PC) | `dvc pull`, `dvc repro` (validate, train, evaluate, gate), `dvc push`, commit `dvc.lock` + `reports/` back to the branch, publish plots to the `ml-reports` branch, set the `quality-gate` status, post/update the report comment on the open PR |
| PR `yassine` -> `main` opened | `pr-report.yml` (GitHub cloud) | posts the report already committed in `reports/pr_report.md` |
| merge into `main` | `ml-pipeline.yml` (this PC) | `dvc repro` (re-checks the gate against the current champion, no retraining) then `python main.py register` -> `@candidate` |

The PR comment shows the verdict, every gate check with its threshold, latency,
`dvc metrics diff` / `dvc params diff` against `main`, and the training and
test-set plots. A rejected model sets `quality-gate` to failure, which blocks
the merge once branch protection is on (step 6 below). Promotion to
`@champion` stays manual (`python main.py promote N`), see "Quality gate".

Latency is measured on the runner's CPU: keep the laptop **on mains power**,
on battery Windows throttles the CPU and p95 can grow ~4x.

One-time setup:

1. Create a **private** GitHub repository and push this project. Never use a
   self-hosted runner on a public repo: anyone could run code on your PC.
2. GitHub → Settings → Actions → Runners → *New self-hosted runner* →
   Windows x64. Follow the commands in `C:\actions-runner`; when `config.cmd`
   asks for labels, add `gpu`.
3. Start the runner with `C:\actions-runner\run.cmd` (runs as your user, so it
   sees Python, the GPU and `C:\mlops`). Installing it as a service also
   works, but the service account then needs write access to `C:\mlops`.
4. Run `.\scripts\setup_mlops.ps1` once to create the shared venv in
   `C:\mlops\venv`.
5. Keep `.\scripts\start_mlflow.ps1` running whenever the pipeline may run.
6. Branch protection: GitHub -> Settings -> Branches -> *Add rule* for `main`:
   require a pull request before merging, and require the status check
   `quality-gate` (it appears in the list after the first `yassine` run).
   Leave the `ml-reports` branch unprotected (CI writes plots to it).

The first full 80-epoch training took about 21 hours on the RTX 3050 laptop GPU
(~15 min per epoch with `model.workers: 0`, batch 8, GPU starved by the data
loader). The config now uses 4 loader workers and batch 16 (peak 4.2 GB VRAM).
The job timeout is 24 h and only one pipeline runs at a time. Keep the laptop on the charger and sleep disabled.

## Hyperparameter tuning (Optuna)

```powershell
python main.py tune                       # config tuning: (20 trials x 10 epochs, ~8 h)
python main.py tune --trials 2 --epochs 1 --study smoke   # quick check only
python main.py tune --trials 0            # rewrite reports/tuning.json from the stored study
```

**From CI:** put `[tune]` in the commit message of a push to `yassine` (or use
Actions → tune → Run workflow). `tune.yml` runs the study on the GPU runner and
commits `reports/tuning.json` back to the branch; `ml-pipeline` skips `[tune]`
pushes, so no training starts. Apply the result in the next (normal) commit.

- Searches the `tuning.space` hyperparameters on a **seeded stratified sample**
  (`train_fraction` / `val_fraction`, per class group fire/smoke/both/background)
  of train and val. The test split is never read. Ultralytics `fraction` is not
  used (it would take a class-ordered prefix).
- Objective: `tuning.objective` weights over fire recall, smoke recall (at
  `evaluation.confidence`, as the gate measures them) and mAP50 on the val subset.
  Trial 0 is the current `training:` values (baseline); weak trials are pruned
  by a median pruner.
- The study lives in `tuning.storage` (SQLite under `C:\mlops\optuna`,
  `FIREGUARD_OPTUNA_STORAGE` overrides), so an interrupted run resumes with the
  same command. A study refuses to resume if the training base, search space or
  subset settings changed (fingerprint): use a new `--study` name.
- MLflow experiment `fireguard-tuning`: one parent run, one nested run per trial.
- Output `reports/tuning.json`: baseline, best params/metrics, parameter
  importances (fANOVA) and the command to apply the best values.

**Apply the result** with a full 80-epoch run (scores from 10-epoch subsets
transfer imperfectly, so the gate decides):

```powershell
dvc exp run -S training.lr0=0.0011 -S ++training.cls=0.9 ...   # copy apply_command
```

`++` is needed for keys not yet present under `training:` (weight_decay, cls,
mixup). Tuning is deliberately **not a DVC stage**: it explores, with an external
SQLite study, and must never change the pipeline by itself; the chosen values
enter `training:` through a reviewed commit. Tuning also rewrites the
Ultralytics label caches next to `labels/train` and `labels/val` (DVC-ignored);
the next full training rescans them (~1 min).

## Serving image (FastAPI in Docker)

`serving/` is a FastAPI app (`uvicorn --factory serving.app:create_app`, port 8000):

| Endpoint | Purpose |
|---|---|
| `GET /health` | liveness, always 200 |
| `GET /ready` | 200 once the model is loaded, its sha256 matches `release.json` and the model card, and the contract self-test passed; otherwise 503 with the problems |
| `GET /metadata` | model version, sha256, MLflow run, git commit, classes, alert threshold, `auth_required` |
| `POST /predict` | multipart `file` (JPEG/PNG/WEBP/BMP, max 10 MiB / 40 MP): boxes + `alert` (any box at or above the registered `operating_threshold`). 413 too large, 415 not an image, 400 corrupt, 503 not ready |
| `GET /dashboard` | live camera page (static, no key needed to load it; it asks for the API key) |
| `GET /metrics` | Prometheus metrics, no key, not in the OpenAPI schema; on `FIREGUARD_METRICS_PORT` (9090 in the image and the cluster, reachable there only from Prometheus); on the API port only when the variable is unset (local `uvicorn`). Every `/predict` also logs one JSON line (logger `fireguard.predictions`, features only, no image/key/IP). See [MONITORING.md](MONITORING.md) |

**Live dashboard:** open `/dashboard` (local: http://127.0.0.1:8000/dashboard;
staging: http://staging.fireguard.localhost:8080/dashboard; prod:
http://fireguard.localhost:8080/dashboard), enter the API key and press Start.
The browser opens the webcam, sends one frame at a time (JPEG, long side ≤ 640)
to `/predict`, and draws the boxes (fire red, smoke amber), the ALERT banner,
model version, threshold, inference time, FPS and a log of recent alerts. An
image upload works without a camera. The camera runs in the browser (the pod
has none), which requires a secure context: `localhost`, `127.0.0.1` and
`*.localhost` qualify; other hosts need HTTPS. The page is plain HTML/JS with no
CDN, served with a strict Content-Security-Policy; the key stays in
`sessionStorage`.

Settings (env): `FIREGUARD_MODEL_DIR` (/opt/model), `FIREGUARD_CONTRACT`,
`FIREGUARD_MAX_UPLOAD_BYTES`, `FIREGUARD_MAX_PIXELS`, `FIREGUARD_TORCH_THREADS` (2),
`FIREGUARD_METRICS_PORT` (9090 in the image; unset: `/metrics` on the API port),
`FIREGUARD_API_KEY` or `FIREGUARD_API_KEY_FILE` (file wins).

**API key:** when a key is set, `/metadata` and `/predict` require the header
`X-API-Key` (constant-time check) and answer 401 otherwise; `/health` and `/ready`
stay open for the Kubernetes probes. No key = auth off (local smoke tests). If
`FIREGUARD_API_KEY_FILE` points to a missing or empty file the service refuses to
start, so a broken secret mount never yields an open API. In the cluster the key
comes from a Sealed Secret mounted as a file (see "Local cluster and GitOps deployment").

The model is **baked into the image** and the tag is the registry version:

```powershell
.\scripts\build_image.ps1 -Ref champion   # or candidate | <N> | local (-> tag "dev")
```

It runs `python main.py export-model --ref ...` (downloads the version from
MLflow and checks the weights' sha256 against the registry tag and the model
card), builds `fireguard-api:v<N>` (`docker build --target model`), scans it with
Trivy, and smoke-tests it read-only (`--read-only --tmpfs /tmp`, including `/metrics`).
When the export carries a drift reference it also builds, scans and checks
`fireguard-drift:v<N>` (`--target drift`: Evidently, no torch, never in the API image). Any
failure deletes the tags. Version tags are immutable: rebuilding an existing `v<N>` is
refused; only `dev` can be overwritten.

The `base` target (no model) is what `container.yml` builds and scans on every
push/PR; `/ready` is 503 there by design. It also builds and scans `drift-base` (the drift job
without a reference, which must fail cleanly).

## Dependency locks

| File | For | How |
|---|---|---|
| `requirements/serving.txt` | the Docker image (Linux, CPU torch, headless OpenCV) | `uv pip compile` with `--generate-hashes`; installed with `--require-hashes --no-deps` |
| `requirements/drift.txt` | the drift job image (Linux, Evidently, `pandas<3`, no torch) | same as serving.txt |
| `requirements/test.txt` | unit tests in cloud CI (no torch; Evidently for the drift tests) | same, `--universal` |
| `requirements.lock` | the training venv (Windows, CUDA torch; no Evidently: the drift tests that need it are skipped there and run in CI) | `pip freeze`; bump a flagged pin in place, then `pip install -r` + `pip check` |

Regenerate the hashed locks with `.\scripts\lock_deps.ps1` after editing a
`requirements/*.in` file; `tests/test_locks.py` checks they stay CPU-only and fully hashed.
The base image is pinned by digest in the `Dockerfile`; bump the digest
deliberately (and re-run Trivy) rather than using a moving tag.

## Trivy policy

Trivy runs on the image (`--scanners vuln`), the Dockerfile (`config`) and the
locks (`fs`: `requirements/*.txt` and, in the `scan-training-lock` job of
`container.yml`, the training `requirements.lock`), failing on **HIGH/CRITICAL vulnerabilities that have a fix**. The
fix is always to bump the pin or the base digest. Only when no fix exists or the
code path is unreachable may an entry go in `.trivyignore.yaml`, with an `id`, a
`statement` explaining why, and an `expired_at` at most 90 days ahead.

## Local cluster and GitOps deployment

Details: [infra/README.md](../infra/README.md) (Terraform, k3d, Argo CD) and
[deploy/README.md](../deploy/README.md) (Helm chart, release, rollback).

```powershell
.\scripts\cluster.ps1 up       # k3d cluster + registry (localhost:5005), staging/prod/argocd namespaces, Argo CD, monitoring
.\scripts\cluster.ps1 status   # nodes, namespaces, Argo CD applications
.\scripts\cluster.ps1 down     # destroy everything (frees ~2 GB RAM; backs up the sealing key first)
.\scripts\cluster.ps1 backup-key  # export the Sealed Secrets key to C:\mlops\sealed-secrets\ 
.\scripts\cluster.ps1 restore-key # load it back and restart the controller
```

**Keep `C:\mlops\sealed-secrets\` safe** (never in Git): it holds the key that
decrypts every committed SealedSecret. The first `up` creates it; every later `up`
re-installs it before the controller starts, so a recreated cluster still
unseals the secrets already in Git.

Argo CD watches `main`: `deploy/argocd/apps` (app-of-apps) defines
`fireguard-staging` and `fireguard-prod`, each rendering
`deploy/helm/fireguard-api` with `values-<env>.yaml`. The image tag in that file
**is** what runs in the environment, so every deployment is a Git change:

0. Once per environment (and to rotate): `.\scripts\seal_secret.ps1 -Env staging|prod`
   generates the API key (plaintext only in `C:\mlops\secrets\fireguard-api-key-<env>.txt`)
   and writes its SealedSecret ciphertext into `values-<env>.yaml`; commit it through a PR.
1. `.\scripts\build_image.ps1 -Ref champion` -> `fireguard-api:vN` (exported, Trivy-scanned, smoke-tested)
2. `.\scripts\publish_image.ps1 -Tag vN` -> pushed to the cluster registry (existing `vN` tags are never overwritten)
3. `.\scripts\release.ps1 -Env staging -Tag vN` -> edits `values-staging.yaml`; commit it on `yassine`, PR, merge
4. Argo CD syncs staging; `.\scripts\smoke_test_env.ps1 -Env staging` must pass
5. `.\scripts\release.ps1 -Env prod -Tag vN` (refused unless staging runs `vN` and its smoke test passes) -> PR, merge
6. `.\scripts\smoke_test_env.ps1 -Env prod`

`smoke_test_env.ps1` reads the key from `C:\mlops\secrets\` and also checks that
`/predict` and `/metadata` answer 401 without it.

**Rollback** = `git revert <release commit>` through a PR: Argo CD syncs the
previous tag back. `release.ps1` prints this command for the commit it
prepares. `argocd app rollback` is not used because auto-sync would immediately
re-apply what is in Git.

Argo CD UI: `kubectl port-forward svc/argocd-server -n argocd 8081:443`, then
http://localhost:8081 (user `admin`, password from the
`argocd_admin_password_command` Terraform output).

Monitoring (Grafana, Prometheus, Alertmanager, Loki, drift job): see [MONITORING.md](MONITORING.md).
Grafana: `kubectl -n monitoring port-forward svc/grafana 3000:80`, then http://localhost:3000
(user `admin`, password from the `grafana_admin_password_command` Terraform output).

### Security baseline (staging and prod)

| Control | Where |
|---|---|
| Pods non-root (uid 10001), read-only root FS, no privilege escalation, all capabilities dropped, seccomp RuntimeDefault; namespaces enforce Pod Security `restricted` | chart `templates/deployment.yaml`, `infra/terraform/platform/namespaces.tf` |
| Least privilege: the app's ServiceAccount mounts no token and has **no** Role/RoleBinding | chart `templates/serviceaccount.yaml`, `tests/test_deploy.py` |
| Secrets only as SealedSecrets (strict scope: bound to name + namespace); the API key is mounted as a 0400 file, never an env var | chart `templates/sealedsecret.yaml`, `scripts/seal_secret.ps1` |
| NetworkPolicy: default deny in and out; in only from Traefik on the HTTP port and from Prometheus (`monitoring`) on the metrics port, out only DNS; the drift job may only reach Loki, the Pushgateway and DNS | chart `templates/networkpolicy.yaml`, `templates/drift-cronjob.yaml` |
| Requests/limits on every container, plus ResourceQuota + LimitRange per namespace | chart `values*.yaml`, `namespaces.tf`, Argo CD and sealed-secrets values |
| Argo CD: built-in `default` project locked (no repos, no destinations); `fireguard` project may deploy only the 11 kinds the chart renders, only to staging/prod, no cluster-scoped resources; RBAC default `role:readonly`; a `deployer` account can only get/sync fireguard apps | `deploy/argocd/apps/project.yaml`, `infra/terraform/platform/` |
| Monitoring namespace enforces Pod Security `restricted` (node-exporter alone in the `privileged` namespace `node-exporter`); Alloy reads logs through the API with Roles in staging/prod only; Grafana's password is generated in-cluster | `infra/terraform/platform/monitoring.tf`, `values/` |
