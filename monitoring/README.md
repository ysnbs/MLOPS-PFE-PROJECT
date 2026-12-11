# Local monitoring: Prometheus + Grafana

Run Prometheus and Grafana on your machine and watch the FireGuard API live: traffic,
latency, errors, inference time, detections, alert rate and input-image statistics.
You only need Docker and the API running on this machine.

```
browser / dashboard ──► FireGuard API (uvicorn, :8000) ──► GET /metrics
                                                              ▲
                          Prometheus (:9090) ── scrapes every 5 s
                                ▲
                          Grafana (:3000) ── PromQL queries ──► "FireGuard API" dashboard
```

## Run it

1. Export a model and start the API (from the project root):

   ```powershell
   python main.py export-model --ref champion        # or local | candidate | <N>
   $env:FIREGUARD_MODEL_DIR = "build\model"
   python -m uvicorn --factory serving.app:create_app --host 127.0.0.1 --port 8000
   ```

   Leave `FIREGUARD_METRICS_PORT` unset: the API then serves `/metrics` on port 8000.

2. Start Prometheus and Grafana:

   ```powershell
   docker compose -f monitoring/docker-compose.yml up -d
   ```

3. Send some traffic: open the camera dashboard at http://127.0.0.1:8000/dashboard,
   or post images to `/predict`.

4. Look at the results:

   | What | URL |
   |---|---|
   | Grafana dashboard (no login) | http://localhost:3000/d/fireguard-api |
   | Prometheus targets (should be UP) | http://localhost:9090/targets |
   | Raw metrics of the API | http://127.0.0.1:8000/metrics |

Stop with `docker compose -f monitoring/docker-compose.yml down`.

## How the pieces connect

| File | Role |
|---|---|
| `serving/metrics.py` | defines the metrics (counters, histograms, gauges) in a per-app registry |
| `serving/app.py` | `record_request` middleware times every request; `/predict` records each prediction; `/metrics` returns the registry in Prometheus text format |
| `prometheus.yml` | scrape target `host.docker.internal:8000/metrics` (the host seen from Docker) |
| `grafana/datasources/prometheus.yml` | Grafana datasource `uid: prometheus` at `http://prometheus:9090` |
| `grafana/provisioning-dashboards.yml` | loads every JSON file in `grafana/dashboards/` at startup |
| `grafana/dashboards/fireguard-api.json` | the dashboard; every panel queries the `prometheus` datasource |

The API never pushes anything: Prometheus pulls `/metrics`, and Grafana only talks to Prometheus.

## Dashboard panels

- **Service:** model ready, served model (version, sha256, threshold), requests/s by route,
  `/predict` latency p50/p95/p99, error rate by status.
- **Model:** inference time p50/p95, alert rate, detections/s by class, confidence
  distribution, boxes per image.
- **Input images:** brightness p10/p50/p90, contrast, mean image size. A shift in these is the
  first sign of data drift (night cameras, a new camera model, a dirty lens).

## Useful PromQL

```promql
rate(fireguard_predictions_total[1m])                         # predictions per second
histogram_quantile(0.95, sum by (le) (rate(fireguard_inference_duration_seconds_bucket[5m])))
sum by (class) (rate(fireguard_detections_total[5m]))         # detections per class
sum(rate(fireguard_alerts_total[5m])) / sum(rate(fireguard_predictions_total[5m]))
```

## Troubleshooting

- **Target DOWN in Prometheus:** the API is not running on port 8000, or (on Linux) it listens on
  127.0.0.1 only; start it with `--host 0.0.0.0` there so the container can reach it.
- **Empty panels:** no traffic yet; send a few images and wait one scrape (5 s).
- **`/metrics` returns 404:** `FIREGUARD_METRICS_PORT` is set, so metrics are on that port instead;
  unset it, or change the target in `prometheus.yml`.
