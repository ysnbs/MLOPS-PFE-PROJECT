# FireGuard monitoring: runbook

Production monitoring of the FireGuard API on the local k3d cluster: latency, throughput,
errors, resources, prediction distributions, data drift and alerts.

Without a cluster, the local Prometheus + Grafana stack in
[monitoring/README.md](../monitoring/README.md) scrapes the API on this machine.

| Piece | What | Where |
|---|---|---|
| Metrics | `GET /metrics` (Prometheus text) on the metrics port | `serving/metrics.py`, `serving/app.py` |
| Prediction log | one JSON line per `/predict` (logger `fireguard.predictions`) | `serving/metrics.py` |
| Shared features | image + detection features, used by the log and the drift reference | `src/features.py` |
| Drift reference | val split as the candidate model sees it (DVC stage `drift_reference`) | `src/drift_reference.py`, `reports/drift_reference.{csv,json}` |
| Drift job | Loki rows vs reference with Evidently, results to the Pushgateway | `serving/drift.py`, Dockerfile target `drift` |
| Monitoring stack | Prometheus, Alertmanager, Grafana, kube-state-metrics, node-exporter, Loki, Alloy, Pushgateway | `infra/terraform/platform/monitoring.tf`, `values/*.yaml` |
| Dashboard | "FireGuard API" (Grafana, provisioned from Git) | `infra/terraform/platform/dashboards/fireguard-api.json` |
| Scrape config, alerts, drift CronJob | ServiceMonitor, PrometheusRule, CronJob (+ PVC, NetworkPolicy) | `deploy/helm/fireguard-api/templates/`, values `monitoring.*`, `drift.*` |

## Architecture

```
            staging / prod namespaces (PSA restricted)                 monitoring namespace (PSA restricted)
 ┌─────────────────────────────────────────────────────┐      ┌───────────────────────────────────────────────┐
 │ fireguard-api pod                                   │      │                                               │
 │   :8000 http  <── Traefik ingress (API, dashboard)  │      │  Prometheus ──scrape :9090/metrics──────────┐ │
 │   :9090 /metrics <── only Prometheus (NetworkPolicy)│◄─────┼──(ServiceMonitor)                           │ │
 │   stdout: JSON line per prediction ─────────────────┼──┐   │      │ rules (PrometheusRule)               │ │
 │                                                     │  │   │      ▼                                      │ │
 │ fireguard-api-drift CronJob (drift image, same tag) │  │   │  Alertmanager ── receiver "null" (default)  │ │
 │   reads /opt/model/drift_reference.csv              │  │   │                                             │ │
 │   query Loki ───────────────────────────────────────┼──┼──►│  Loki (single binary, 3 d) ◄── Alloy ◄──────┼─┘ (pod logs via
 │   push fireguard_drift_* ───────────────────────────┼──┼──►│  Pushgateway ◄── scraped by Prometheus      │   Kubernetes API)
 │   HTML report -> PVC (last N)                       │  │   │                                             │
 └─────────────────────────────────────────────────────┘  │   │  Grafana: datasources Prometheus + Loki,    │
                                                          └──►│  dashboard "FireGuard API" (ConfigMap)      │
 node-exporter namespace (PSA privileged): node-exporter       └───────────────────────────────────────────────┘

 training side (GPU runner):  train ─► drift_reference (val split, candidate, evaluation.confidence)
                              ─► register (reference added to the MLflow model dir, tag drift_reference_sha256)
                              ─► export-model (build/model/drift_reference.csv, sha256 in release.json)
                              ─► build_image.ps1: fireguard-api:vN + fireguard-drift:vN
```

## Metrics catalogue

All metrics carry the Prometheus target labels (`namespace`, `pod`, `job="fireguard-api"`).
Labels are low-cardinality by design: route **templates** (`/predict`, `/static`, `unmatched`
for 404s), never raw paths, image data, file names, API keys or client addresses.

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
| `fireguard_drift_share` | gauge | | share of features that drifted (last drift run) |
| `fireguard_drift_detected` | gauge | | 1 when that share reached `drift.driftShare` |
| `fireguard_drift_feature_score`, `fireguard_drift_feature_detected` | gauge | `feature` | Evidently score / verdict per feature |
| `fireguard_drift_rows`, `fireguard_drift_insufficient_data` | gauge | | rows compared; 1 when below `drift.minRows` |
| `fireguard_drift_last_run_timestamp_seconds`, `fireguard_drift_info` | gauge | `version` | when the job ran, which model it compared |

The drift metrics come from the Pushgateway (job `fireguard-drift`, label `namespace` = the
environment, kept with `honor_labels`). Pod CPU/memory, restarts and readiness come from
cAdvisor and kube-state-metrics.

**Where `/metrics` is served.** On the port in `FIREGUARD_METRICS_PORT`: the image sets it to
9090 (Dockerfile) and the chart to `metrics.port`, so in a container the metrics are on their
own port, which the Ingress never routes and the NetworkPolicy opens only to the Prometheus
pods of the `monitoring` namespace; the API port answers 404 on `/metrics`, and a plain
`docker run -p 8000:8000` never exposes them. Without the variable (local
`uvicorn --factory serving.app:create_app`, outside the image) `/metrics` is on the API port.
Either way it needs no API key and is not in the OpenAPI schema.
uvicorn runs one worker per container (Dockerfile `CMD`), so the in-process registry is exact;
scale with replicas, not workers (multiple workers would need prometheus_client's
multiprocess mode).

**Prediction log line** (stdout, one JSON object, no other text):

```json
{"ts":"2026-12-06T22:47:36.247+00:00","logger":"fireguard.predictions","model_version":"7",
 "width":640,"height":480,"brightness":112.4,"contrast":51.3,"n_boxes":1,
 "count_smoke":0,"max_conf_smoke":0.0,"count_fire":1,"max_conf_fire":0.91,
 "alert":true,"inference_ms":182.4}
```

The feature columns (`width` .. `max_conf_<class>`) are produced by `src/features.py`, the
same code the drift reference stage uses, so production rows and reference rows are
comparable by construction.

Loki also keeps the API's other stdout lines for its retention period (72 h): uvicorn access
logs, which carry the request path and the client address as seen by the pod (the Traefik
proxy's IP, not the end client's), and the application logs.

## Dashboards

Grafana loads the "FireGuard API" dashboard (folder General, uid `fireguard-api`) from the
ConfigMap `monitoring/grafana-dashboard-fireguard-api` (label `grafana_dashboard: "1"`), created
by Terraform from `infra/terraform/platform/dashboards/fireguard-api.json`. Edit the JSON in
Git and re-apply the platform stack (UI edits are not persisted). Panels, per environment
(variable `namespace`): ready pods and model readiness, served model version/sha/threshold,
drift (share, rows, age, verdict), req/s by route, `/predict` p50/p95/p99, error ratio by
status, inference p50/p95, alert ratio and alerts/min, detections by class, confidence
heatmap, boxes per image, drift score per feature, brightness/contrast/size of the inputs,
CPU and memory per pod against the limit, restarts, and the prediction log lines from Loki.
kube-prometheus-stack also provisions its standard Kubernetes dashboards.

## Alerts

Defined in `deploy/helm/fireguard-api/templates/prometheusrule.yaml` when
`monitoring.enabled` and `monitoring.alerts.enabled`; **every threshold is a value** under
`monitoring.alerts` (defaults in `values.yaml`, overrides in `values-<env>.yaml`):

| Alert | Fires when | Value keys |
|---|---|---|
| `FireGuardApiDown` (critical) | no API target answers the scrape | `apiDown.for` |
| `FireGuardReplicasUnavailable` | fewer available pods than desired, or a model not ready | `replicasUnavailable.for` |
| `FireGuardPodRestarts` | container restarts within a window | `restarts.count`, `restarts.window` |
| `FireGuardHigh5xxRatio` (critical) | share of 5xx responses | `errorRatio.threshold`, `errorRatio.for` |
| `FireGuardHighLatencyP95` | `/predict` p95 over the threshold | `latencyP95.seconds`, `latencyP95.for` |
| `FireGuardCpuNearLimit` / `FireGuardMemoryNearLimit` | usage / limit per pod | `cpuLimitRatio.*`, `memoryLimitRatio.*` |
| `FireGuardModelVersionMismatch` | a pod serves another version than `image.tag` | `modelVersion.for` |
| `FireGuardAlertRateAnomaly` | alerts/predictions above a ceiling, or above a factor of its own baseline | `alertRatio.max`, `.baselineFactor`, `.baselineWindow`, `.window`, `.minPredictions`, `.for` |
| `FireGuardAlertsAbsent` (prod) | traffic but no fire/smoke alert at all for a long window | `alertsAbsent.enabled`, `.window`, `.minPredictions`, `.for` |
| `FireGuardNoPredictions` (prod) | no prediction at all for a window | `noPredictions.enabled`, `.window`, `.for` |
| `FireGuardDriftDetected` | last drift run: drifted share reached `drift.driftShare` | `drift.for` (alert) + `drift.driftShare` |
| `FireGuardDriftJobStale` / `FireGuardDriftResultMissing` | no drift result for too long | `drift.staleAfterHours` |

kube-prometheus-stack adds its default Kubernetes rules (minus etcd, scheduler,
controller-manager, kube-proxy and API server, which k3s does not expose); `KubeJobFailed`
covers a failing drift job. Rules are validated by `promtool check rules` in CI
(`.github/workflows/infra.yml`) on the rendered staging, prod and "everything on" charts.

### Notifications

Alertmanager routes everything to the receiver `null`: alerts are visible in the Alertmanager
and Grafana UIs but sent nowhere, which is safe on a laptop. To notify Slack (same idea for
e-mail with `auth_password_file`), keep the credential out of Git:

```powershell
kubectl -n monitoring create secret generic alertmanager-slack --from-literal=url=https://hooks.slack.com/services/...
```

then, in `infra/terraform/platform/values/kube-prometheus-stack.yaml`:

```yaml
alertmanager:
  alertmanagerSpec:
    secrets: [alertmanager-slack]        # mounted at /etc/alertmanager/secrets/alertmanager-slack/
  config:
    route:
      receiver: slack
    receivers:
      - name: "null"
      - name: slack
        slack_configs:
          - api_url_file: /etc/alertmanager/secrets/alertmanager-slack/url
            channel: "#fireguard"
            send_resolved: true
```

and `.\scripts\cluster.ps1 up`. Only the file path is in Git.

## Drift workflow

1. **Reference** (training side). The DVC stage `drift_reference` runs after `train`: the
   candidate model predicts every **val** image (never test) at `evaluation.confidence`, with
   the API's decoding (EXIF transpose, RGB) and the model's input size, and writes
   `reports/drift_reference.csv` (DVC-cached) and `reports/drift_reference.json` (uncached
   out in Git, not a DVC metric: model sha256, CSV sha256, rows, column means).
2. **Registration.** `python main.py register` refuses a candidate whose reference was built for
   other weights; it adds the CSV to the run's `model/` artifacts and tags the version
   `drift_reference_sha256`.
3. **Export and images.** `export-model` copies the reference next to the weights, checks its
   sha256 against the tag and records it in `release.json`; `build_image.ps1` then builds,
   scans and checks `fireguard-drift:<tag>` (Dockerfile target `drift`) next to
   `fireguard-api:<tag>`, and `publish_image.ps1` pushes both. Versions registered before this
   existed export without a reference (warning) and get no drift image.
4. **Job.** With `drift.enabled: true` in `values-<env>.yaml`, the CronJob
   `fireguard-api-drift` runs `python -m serving.drift` on `drift.schedule`: it reads the
   prediction lines of the last `drift.windowHours` from Loki (only lines of the served model
   version, so a rollout never mixes models), and
   - below `drift.minRows` rows: logs `"status": "insufficient_data"`, pushes the row count and
     `fireguard_drift_insufficient_data 1`, no verdict;
   - otherwise runs Evidently `DataDriftPreset` (Evidently picks the test per column: K-S /
     chi-square on small samples, Wasserstein / Jensen-Shannon distances on large ones) on the
     columns in `drift.columns` (default: all but `width`/`height`, see below), dataset
     drift = share of drifted columns
     ≥ `drift.driftShare`; pushes the `fireguard_drift_*` metrics, writes the HTML report.
   The job prints one JSON summary line (in Loki too) and exits non-zero only when Loki, the
   Pushgateway or the reference is unusable.

Input sizes are logged and kept in the reference and the dashboard, but the default
`drift.columns` leaves `width`/`height` out of the drift verdict: each client sends its own
resolution (the dashboard's webcam: long side ≤ 640 px, unlike the 1280x720 val images), so
they would drift by design and flag every run. Set `drift.columns: []` to compare every
column, e.g. for fixed cameras whose resolution is part of the expected input. The names must
exist in the reference (`count_<class>`, `max_conf_<class>` follow the model's classes), or
the job fails with "columns ... are not in the drift reference".

Run it now instead of waiting for the schedule:

```powershell
kubectl -n prod create job --from=cronjob/fireguard-api-drift drift-manual
kubectl -n prod logs -f job/drift-manual
```

### Drift reports

The job keeps the last `drift.keepReports` HTML reports on the PVC
`fireguard-api-drift-reports`. To read them, start a throw-away pod on that volume (same image,
PSA restricted) and copy them out:

```powershell
$tag = "v7"   # the image.tag of the environment
$spec = @{ spec = @{
  securityContext = @{ runAsNonRoot = $true; runAsUser = 10001; seccompProfile = @{ type = "RuntimeDefault" } }
  containers = @(@{ name = "reports"; image = "fireguard-registry:5005/fireguard-drift:$tag"; command = @("sleep", "600")
    securityContext = @{ allowPrivilegeEscalation = $false; readOnlyRootFilesystem = $true; capabilities = @{ drop = @("ALL") } }
    resources = @{ requests = @{ cpu = "10m"; memory = "32Mi" }; limits = @{ cpu = "100m"; memory = "64Mi" } }
    volumeMounts = @(@{ name = "reports"; mountPath = "/reports" }) })
  volumes = @(@{ name = "reports"; persistentVolumeClaim = @{ claimName = "fireguard-api-drift-reports" } }) } } | ConvertTo-Json -Depth 10 -Compress
kubectl -n prod run drift-reports --image "fireguard-registry:5005/fireguard-drift:$tag" --restart Never --overrides $spec
kubectl -n prod wait --for=condition=Ready pod/drift-reports
kubectl -n prod exec drift-reports -- ls /reports
kubectl -n prod cp drift-reports:/reports/<file>.html .\drift-report.html
kubectl -n prod delete pod drift-reports
```

## Access (port-forwards, local use only)

| UI | Command | URL |
|---|---|---|
| Grafana | `kubectl -n monitoring port-forward svc/grafana 3000:80` | http://localhost:3000 (user `admin`) |
| Prometheus | `kubectl -n monitoring port-forward svc/kps-prometheus 9090` | http://localhost:9090 (Status → Targets) |
| Alertmanager | `kubectl -n monitoring port-forward svc/kps-alertmanager 9093` | http://localhost:9093 |
| Loki | Grafana → Explore → Loki, e.g. `{namespace="prod", container="api"} \|= "fireguard.predictions"` | |
| Pushgateway | `kubectl -n monitoring port-forward svc/pushgateway 9091` | http://localhost:9091 |

Grafana admin password (generated by the chart into the Secret `monitoring/grafana` on first
install, kept on upgrades, never in Git or in the Terraform state):

```powershell
[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String((kubectl -n monitoring get secret grafana -o jsonpath='{.data.admin-password}')))
```

(also printed by `terraform -chdir=infra/terraform/platform output grafana_admin_password_command`).
The existing Traefik ingress on port 8080 is unchanged: no monitoring UI is exposed through it.

## Versions and sizing

Pinned in `infra/terraform/platform/variables.tf`: kube-prometheus-stack `94.5.0` (operator
v0.95.2, Prometheus v3.16.0, Alertmanager v0.35.1, Grafana 13.3.2), loki `7.7.0` (single
binary), alloy `1.16.0` (Alloy v1.22.0), prometheus-pushgateway `3.11.2` (v1.11.4). Python:
`prometheus-client` 0.26.0 (API and drift image), `evidently` 0.7.23 with `pandas<3` (drift image
and unit tests; Evidently 0.7.23 still imports a pandas API removed in pandas 3).

| Component | Requests | Limits | Storage |
|---|---|---|---|
| Prometheus (+ config reloader) | 105m / 400Mi | 1.2 CPU / 1072Mi | local-path 4Gi, retention 3 d or 3 GB |
| Alertmanager (+ config reloader) | 15m / 48Mi | 300m / 144Mi | 72 h |
| Prometheus Operator | 20m / 64Mi | 200m / 192Mi | |
| Grafana (+ 2 sidecars) | 35m / 352Mi | 900m / 896Mi | none (provisioned) |
| kube-state-metrics | 10m / 32Mi | 100m / 128Mi | |
| node-exporter (per node, 2 nodes) | 10m / 24Mi | 200m / 64Mi | |
| Loki (single binary) | 50m / 192Mi | 500m / 512Mi | local-path 2Gi, retention 72 h |
| Alloy (+ config reloader) | 25m / 112Mi | 500m / 304Mi | |
| Pushgateway | 5m / 16Mi | 100m / 64Mi | |
| Drift job (per env, while running) | 100m / 384Mi | 1 CPU / 1Gi | PVC 256Mi |

Requests total about 0.3 CPU and 1.25 GiB. The small helpers (config reloaders, Grafana
sidecars, node-exporter) have a 200m CPU limit: at 50-100m they were throttled 30-40% of the
time (CPUThrottlingHigh) while using almost nothing on average. Grafana's limit leaves room
for its ~250-400 Mi working set; measured usage is in the table "RAM cost" below.
The drift job fits the existing staging/prod ResourceQuota (rolling update of the API plus one
drift pod), so the quotas are unchanged.

### RAM cost

Measured on the local k3d cluster (`kubectl top pods --containers`, idle, ~20 min after install):

| Component | Working set |
|---|---|
| Prometheus (+ reloader) | ~265-310 Mi (grows with series and retention; limit 1 Gi) |
| Grafana (+ 2 sidecars) | ~250 Mi idle, peaks seen at ~410 Mi (limit 640 Mi) + 2 x ~78 Mi |
| Loki | ~65 Mi |
| Alloy (+ reloader) | ~45 Mi |
| Alertmanager (+ reloader) | ~30 Mi |
| Prometheus Operator, kube-state-metrics | ~26 Mi, ~18 Mi |
| node-exporter (2 nodes), Pushgateway | ~18 Mi, ~8 Mi |
| **Total** | **~0.85 GiB** |

The drift job adds ~300-400 Mi for under a minute every 6 hours when enabled (one run on 300
rows: 12 s). Budget about 1 GiB of RAM on top of the cluster and the API pods; with the
Prometheus retention capped at 3 GB, disk stays under 4 Gi + 2 Gi.

## Troubleshooting

- **Argo CD sync fails with "no matches for kind ServiceMonitor/PrometheusRule"**: the
  monitoring stack (its CRDs) is not installed; run `.\scripts\cluster.ps1 up`, or set
  `monitoring.enabled: false` for that environment.
- **Target down in Prometheus (Status → Targets)**: check the pod's `metrics` port and the
  NetworkPolicy (`kubectl -n prod describe networkpolicy fireguard-api`); the Prometheus pods
  must carry `monitoring.prometheusPodLabels` and live in `monitoring.namespace`.
- **No logs in Loki**: `kubectl -n monitoring logs deploy/alloy`; Alloy only reads the
  `staging` and `prod` namespaces (Role/RoleBinding `alloy` created by its chart there; the
  `fireguard` AppProject ignores them in its orphaned-resources warning).
- **Drift job `insufficient_data`**: fewer than `drift.minRows` prediction lines of the served
  version in the window; send traffic or lower the value.
- **Drift job error "no drift reference"**: the image was built from an export without a
  reference (old registry version); register a new version through the pipeline, or keep
  `drift.enabled: false`.
- **Drift job ImagePullBackOff**: `fireguard-drift:<tag>` is not in the registry:
  `.\scripts\publish_image.ps1 -Tag <tag>` after `build_image.ps1`.
- **Prometheus OOMKilled**: lower `retention`/`retentionSize`, or raise its memory limit in
  `values/kube-prometheus-stack.yaml`.
