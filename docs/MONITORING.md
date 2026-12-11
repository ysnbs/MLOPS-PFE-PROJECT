# FireGuard monitoring

What the API exposes to monitor it in production: Prometheus metrics, one structured
log line per prediction, and a drift job that compares production inputs with the
model's validation data. Any Prometheus-compatible scraper, log store with a
Loki-compatible query API and Pushgateway can consume them; nothing here depends on a
particular hosting setup.

To watch these metrics live, run the local Prometheus + Grafana stack in
[monitoring/README.md](../monitoring/README.md).

| Piece | What | Where |
|---|---|---|
| Metrics | `GET /metrics` (Prometheus text format) | `serving/metrics.py`, `serving/app.py` |
| Prediction log | one JSON line per `/predict` on stdout (logger `fireguard.predictions`) | `serving/metrics.py` |
| Shared features | image + detection features, used by the log and the drift reference | `src/features.py` |
| Drift reference | val split as the candidate model sees it (DVC stage `drift_reference`) | `src/drift_reference.py`, `reports/drift_reference.{csv,json}` |
| Drift job | logged rows vs reference with Evidently, results to a Pushgateway | `serving/drift.py`, Dockerfile target `drift` |

## Metrics catalogue

Labels are low-cardinality by design: route **templates** (`/predict`, `/static`,
`unmatched` for 404s), never raw paths, image data, file names, API keys or client
addresses. HTTP methods outside GET/POST/HEAD/OPTIONS are counted as `other`.

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `fireguard_http_requests_total` | counter | `route`, `method`, `status` | every request; rejected uploads show as `status` 400/401/413/415 |
| `fireguard_http_request_duration_seconds` | histogram | `route` | whole request (upload, decode, inference, response) |
| `fireguard_inference_duration_seconds` | histogram | | model forward pass only |
| `fireguard_predictions_total` | counter | | images the model ran on |
| `fireguard_alerts_total` | counter | | predictions with a box at or above the operating threshold |
| `fireguard_detections_total` | counter | `class` | boxes per class (class names from the model metadata) |
| `fireguard_detection_confidence` | histogram | `class` | box confidences |
| `fireguard_boxes_per_image` | histogram | | boxes per image |
| `fireguard_image_width_pixels`, `fireguard_image_height_pixels` | histogram | | decoded input size |
| `fireguard_image_brightness`, `fireguard_image_contrast` | histogram | | gray mean / std dev (0-255) |
| `fireguard_model_info` | gauge = 1 | `version`, `sha256` (12 chars), `threshold` | served model |
| `fireguard_model_ready` | gauge | | 1 once the model passed its self-test |
| `process_*`, `python_info` | | | process CPU, memory, file descriptors |

Pushed by the drift job (job `fireguard-drift`, grouping key `environment`):

| Metric | Labels | Meaning |
|---|---|---|
| `fireguard_drift_share` | | share of features that drifted (last run) |
| `fireguard_drift_detected` | | 1 when that share reached the configured drift share |
| `fireguard_drift_feature_score`, `fireguard_drift_feature_detected` | `feature` | Evidently score / verdict per feature |
| `fireguard_drift_rows`, `fireguard_drift_insufficient_data` | | rows compared; 1 when below the minimum |
| `fireguard_drift_last_run_timestamp_seconds` | | when the job last ran |
| `fireguard_drift_info` | `version` | which model version was compared |

**Where `/metrics` is served.** On the port in `FIREGUARD_METRICS_PORT`: the image sets
it to 9090, so in a container the metrics are on their own port and the API port answers
404 on `/metrics`; a plain `docker run -p 8000:8000` never exposes them. Without the
variable (local `uvicorn --factory serving.app:create_app`) `/metrics` is on the API port.
Either way it needs no API key and is not in the OpenAPI schema, so keep the metrics port
reachable only by the scraper. uvicorn runs one worker per container (Dockerfile `CMD`),
so the in-process registry is exact; scale with more containers, not workers.

## Prediction log line

Every `/predict` writes one JSON object on stdout, with no other text on the line:

```json
{"ts":"2026-12-06T22:47:36.247+00:00","logger":"fireguard.predictions","model_version":"7",
 "width":640,"height":480,"brightness":112.4,"contrast":51.3,"n_boxes":1,
 "count_smoke":0,"max_conf_smoke":0.0,"count_fire":1,"max_conf_fire":0.91,
 "alert":true,"inference_ms":182.4}
```

| Field | Meaning |
|---|---|
| `ts`, `logger`, `model_version` | UTC time (ms), stream name, served model version |
| `width`, `height` | decoded image size in pixels |
| `brightness`, `contrast` | mean and std dev of a grayscale copy (0-255) |
| `n_boxes`, `count_<class>`, `max_conf_<class>` | detections at the operating threshold, per class count and highest confidence (0 when none) |
| `alert`, `inference_ms` | alert raised; forward-pass time |

The feature columns (`width` .. `max_conf_<class>`) are produced by `src/features.py`, the
same code the drift reference stage uses, so production rows and reference rows are
comparable by construction.

**Privacy.** The line holds only aggregates of the image and of the detections: no pixels,
file name, API key or client IP address. Metrics labels follow the same rule. Other stdout
lines (uvicorn access logs) do carry the request path and the client address as seen by
the container; keep that in mind when choosing a log retention.

## Drift

1. **Reference** (training side). The DVC stage `drift_reference` runs after `train`: the
   candidate model predicts every **val** image (never test) at `evaluation.confidence`,
   with the API's decoding (EXIF transpose, RGB) and the model's input size, and writes
   `reports/drift_reference.csv` (DVC-cached) and `reports/drift_reference.json` (model
   sha256, CSV sha256, rows, column means).
2. **Registration.** `python main.py register` refuses a candidate whose reference was
   built for other weights; it stores the CSV with the model and tags the version
   `drift_reference_sha256`.
3. **Export and image.** `export-model` copies the reference next to the weights, checks
   its sha256 against the tag and records it in `release.json`; `build_image.ps1` then
   builds, scans and checks `fireguard-drift:<tag>` (Dockerfile target `drift`) next to
   `fireguard-api:<tag>`. Versions registered before the reference existed export without
   one (warning) and get no drift image.
4. **Job.** `python -m serving.drift` (the drift image's command), run on a schedule:
   - reads `release.json` and `drift_reference.csv` from the model directory and checks the
     CSV's sha256;
   - queries the log store's `query_range` API for the prediction lines of the last window,
     paging through the entry limit, and keeps only lines of the **served model version**, so
     two versions logging at once are never mixed;
   - **insufficient data:** with fewer rows than the configured minimum it reports
     `"status": "insufficient_data"` and pushes the row count with
     `fireguard_drift_insufficient_data 1`, but gives **no drift verdict**;
   - otherwise runs Evidently `DataDriftPreset` on the selected columns (Evidently picks the
     test per column: K-S / chi-square on small samples, Wasserstein / Jensen-Shannon
     distances on large ones). Dataset drift = share of drifted columns ≥ the configured
     share. It pushes the `fireguard_drift_*` metrics and writes an HTML report, keeping only
     the newest N;
   - prints one JSON summary line and exits non-zero only when the log API, the Pushgateway
     or the reference is unusable (missing, wrong sha256, unknown column).

Settings (`FIREGUARD_DRIFT_*` environment variables, defaults in `DriftSettings`):

| Variable | Meaning |
|---|---|
| `LOKI_URL` | base URL of the Loki-compatible log query API |
| `PUSHGATEWAY_URL` | Prometheus Pushgateway URL |
| `SELECTOR` | LogQL stream selector matching the API's logs |
| `ENVIRONMENT` | Pushgateway grouping key (one result per environment) |
| `WINDOW_HOURS`, `MIN_ROWS` | window of log lines compared; minimum rows for a verdict |
| `SHARE` | share of drifted columns that means dataset drift |
| `COLUMNS` | comma-separated features to compare (empty: every reference column) |
| `MODEL_DIR`, `REPORT_DIR`, `KEEP_REPORTS` | reference location; HTML report directory and how many to keep |
| `TIMEOUT_SECONDS` | HTTP timeout |

Input sizes are logged and kept in the reference, but when clients send different
resolutions (the dashboard's webcam frames have a long side ≤ 640 px, unlike the val
images), `width`/`height` drift by design and would flag every run: leave them out with
`COLUMNS`. Column names must exist in the reference (`count_<class>`, `max_conf_<class>`
follow the model's classes), or the job fails with "columns ... are not in the drift
reference".

## Versions

Python: `prometheus-client` (API and drift image), `evidently` with `pandas<3` (drift image
and unit tests), pinned in `requirements/serving.txt`, `requirements/drift.txt` and
`requirements/test.txt`.
