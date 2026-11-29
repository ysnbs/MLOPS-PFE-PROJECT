# FireGuard ML pipeline: runbook

```
data/fireguard (DVC) ─┐
                      ├─ validate_data ─ train ─ evaluate ─ gate ─► register (MLflow @candidate)
yolo11s.pt (DVC) ─────┘                    │                  │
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

Stage by stage: `python main.py validate-data | train | evaluate | gate | register`.

Quick experiment without touching `config/config.yaml`:

```powershell
dvc exp run -S training.epochs=1 -S training.fraction=0.05   # ~5 min, will fail the gate
dvc exp show
```

## Quality gate

`python main.py gate` writes `reports/gate.json`, tags the MLflow run
`gate=passed|failed` and exits with code 1 when any check fails, which stops
`dvc repro` and the CI job before registration. `register` refuses to run
unless `reports/gate.json` passed and the weights still match its checksum.
See `docs/USE_CASE.md` for the thresholds and why.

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
python main.py clean-labels        # clip boxes to the image, drop 0x0 boxes
dvc add data/fireguard
git add data/fireguard.dvc
```

If the test split changed on purpose: `python main.py freeze-test-set` and
commit `contracts/test_set_manifest.json`. Otherwise `validate_data` fails.

## CI: self-hosted GPU runner

`.github/workflows/ci.yml` runs the unit tests on GitHub-hosted machines for
every push and PR. `.github/workflows/ml-pipeline.yml` runs the full pipeline
on this PC for pushes to `main` touching data, code or config, and on manual
dispatch. It pulls data, runs `dvc repro`, registers the model if the gate
passed, pushes DVC outputs and commits `dvc.lock` + `reports/` back.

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

A full 80-epoch training takes about 11 hours on the RTX 3050 laptop GPU; the
job timeout is 24 h and only one pipeline runs at a time.
