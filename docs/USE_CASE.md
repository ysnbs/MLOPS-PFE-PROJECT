# FireGuard: use case, data and targets

## Use case

FireGuard watches still frames from fixed cameras (warehouses, car parks,
building exteriors) and raises an alert when it sees **fire** or **smoke**.
The model is a YOLO object detector served behind an HTTP API: a frame goes
in, boxes with a class and a confidence come out, and any box above the
operating threshold (`evaluation.confidence`, 0.25) triggers an alert.

What matters, in order:

1. **Do not miss fires.** A missed fire is far more costly than a false
   alarm, so **recall** is the primary metric, fire first, then smoke (smoke
   is often the earliest sign).
2. **Keep false alarms tolerable.** Operators stop trusting a system that
   cries wolf, so fire **precision** has a floor too.
3. **Answer fast enough to matter.** Alerts are only useful within seconds;
   the serving pods run on CPU, so **CPU latency** is gated.

Out of scope for now: video tracking across frames, night/IR cameras,
estimating fire size.

## Dataset

| | |
|---|---|
| Source | Kaggle `sayedgamal99/smoke-fire-detection-yolo` (bootstrap: `python main.py ingest`) |
| Format | YOLO detection, classes `0: smoke`, `1: fire` |
| Location | `data/fireguard/`, versioned with DVC (`data/fireguard.dvc`) |
| Size | 21,527 images, 2.9 GB |

| Split | Images | Background (no box) | Smoke boxes | Fire boxes |
|---|---:|---:|---:|---:|
| train | 14,122 | 6,458 | 7,794 | 9,638 |
| val | 3,099 | 1,375 | 1,756 | 2,176 |
| test | 4,306 | 2,005 | 2,315 | 2,878 |

The many background images (fire-free scenes) are kept on purpose: they are
what teaches the model not to alert on sunsets, red lights and steam.

## Frozen test set

The `test` split is **frozen**. `contracts/test_set_manifest.json` (in git)
holds a SHA-256 of every test image and label plus one aggregate hash. The
`validate_data` pipeline stage recomputes it and **fails the pipeline** if a
single file was added, removed or changed. The stage also fails if test
images also appear in train/val (data leakage).

All gates are measured on this split only. It is never used for training or
for choosing hyperparameters (that is what `val` is for).

Changing the test set is allowed, but only deliberately:

```powershell
python main.py freeze-test-set      # rewrites the manifest
git add contracts/test_set_manifest.json data/fireguard.dvc
git commit -m "data: new frozen test set (reason...)"
```

Metrics from before and after such a commit are not comparable; say so in
the commit message.

## Targets (quality gates)

Defined in `config/config.yaml` under `gates`, checked by `python main.py gate`.

| Gate | Target | Why |
|---|---|---|
| Fire recall @ conf 0.25, IoU 0.5 | ≥ 0.80 | primary safety metric |
| Smoke recall @ conf 0.25 | ≥ 0.70 | early warning; smoke boxes are fuzzier |
| Fire precision @ conf 0.25 | ≥ 0.60 | caps false alarms |
| mAP50 (both classes) | ≥ 0.60 | overall detection quality |
| Regression vs champion | ≤ 0.02 drop per metric | a new model must not be worse than production |
| CPU latency p95 (640 px, 1 image) | ≤ 250 ms | serving pods are CPU-only |
| Weights checksum | equals the sha256 recorded at training | what was evaluated is what ships |
| I/O contract | `contracts/model_contract.yaml` | the API works with any model that passes |

Recall and precision are read **at the operating threshold** from the full
precision/recall curves, not at the F1-optimal threshold Ultralytics prints,
because that is the threshold that actually raises alerts.

These are first targets. Revisit them once the first fully trained model gives
a real baseline: if a full 80-epoch run comfortably beats a target, raise it.
