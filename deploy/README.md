# Deployment (GitOps with Argo CD)

Git (`main`) is the source of truth. Argo CD (installed by `infra/`, see `infra/README.md`)
watches `main` and keeps two environments in sync with it:

| App | Namespace | Values | URL (via Traefik, host port 8080) |
|---|---|---|---|
| `fireguard-staging` | `staging` | `deploy/helm/fireguard-api/values-staging.yaml` (1 replica) | `http://staging.fireguard.localhost:8080` |
| `fireguard-prod` | `prod` | `deploy/helm/fireguard-api/values-prod.yaml` (2 replicas + PDB) | `http://fireguard.localhost:8080` |

`*.localhost` resolves to 127.0.0.1 in browsers; with curl send the header:
`curl.exe -H "Host: staging.fireguard.localhost" http://localhost:8080/ready`.
`/predict` and `/metadata` need the header `X-API-Key` (see "API key" below); `/health` and
`/ready` do not.

```
deploy/
  helm/fireguard-api/        chart: Deployment, Service, ServiceAccount, Ingress, PDB (replicas > 1),
                             NetworkPolicy, SealedSecret (when apiKey.sealed is set),
                             ServiceMonitor + PrometheusRule (monitoring.enabled),
                             drift CronJob + PVC + NetworkPolicy (drift.enabled); no RBAC objects
    values.yaml              safe defaults (auth off: apiKey.sealed empty)
    values-staging.yaml      image.tag (release.ps1) + apiKey.sealed (seal_secret.ps1) for staging
    values-prod.yaml         same for prod
  argocd/apps/               synced by the root app "fireguard-root" (app-of-apps)
    project.yaml             AppProject fireguard: this repo only -> staging, prod; no cluster-scoped
                             kinds; namespaced kinds = exactly what the chart renders
    fireguard-staging.yaml   Application: main, deploy/helm/fireguard-api, values-staging.yaml
    fireguard-prod.yaml      Application: main, deploy/helm/fireguard-api, values-prod.yaml
```

Both Applications sync automatically (`prune`, `selfHeal`), never create namespaces
(Terraform owns them with their quota, limit range and Pod Security `restricted` label), and
keep 10 revisions of history.

## API key (Sealed Secrets)

```powershell
.\scripts\seal_secret.ps1 -Env staging            # reuse C:\mlops\secrets\fireguard-api-key-staging.txt or create one
.\scripts\seal_secret.ps1 -Env prod -Rotate       # new random key (32 bytes, base64url), re-sealed
#   commit values-<env>.yaml on a branch, PR, merge -> Argo CD applies the SealedSecret, pods roll
```

- The plaintext key exists only in `C:\mlops\secrets\fireguard-api-key-<env>.txt` (outside
  the repo, ACL: current user). Clients read it from there; `smoke_test_env.ps1` does too.
- `apiKey.sealed` is `kubeseal --raw --scope strict --namespace <env> --name fireguard-api`
  ciphertext: it only decrypts as the SealedSecret `fireguard-api` in that namespace (a staging
  value copied into prod is useless). Sealing uses the backed-up certificate
  (`C:\mlops\sealed-secrets\tls.crt`, see `infra/README.md` "Sealed Secrets").
- The sealed-secrets controller (kube-system) creates the Secret `fireguard-api`; Argo CD never
  manages a Secret (not in the project whitelist). The Deployment mounts it read-only at
  `/var/run/secrets/fireguard/api-key` (mode 0400 + fsGroup = `-r--r----- root:fireguard`) and
  sets `FIREGUARD_API_KEY_FILE` to that path: the key is never an env var, so it does not show
  in `kubectl describe` or env dumps. A pod annotation holds a hash of the ciphertext, so a
  re-sealed key rolls the pods.
- Empty `apiKey.sealed` = no SealedSecret, no key: auth disabled (chart default only).

## Network and identity

- **NetworkPolicy** (default deny, both directions): ingress only from the Traefik pods
  (`kube-system`, `app.kubernetes.io/name=traefik`) on the http port (8000); egress only to
  CoreDNS (`k8s-app=kube-dns`, UDP/TCP 53). The model is baked into the image, so the API needs
  no outbound traffic. k3s enforces it (embedded kube-router network policy controller):
  verified that a pod in another namespace gets "connection refused" on the Service and the pod
  IP, that the ingress still answers, and that the pod can resolve names but not reach GitHub,
  the registry or the Kubernetes API. Kubelet probes are not affected.
- **Metrics**: `/metrics` is served on its own container port (`metrics.port`, 9090, Service
  port `metrics`), never routed by the Ingress; with `monitoring.enabled` the NetworkPolicy also
  admits the Prometheus pods of the `monitoring` namespace on that port only. The drift job
  (`drift.enabled`) has its own default-deny policy: egress only to Loki (3100), the
  Pushgateway (9091) and DNS, no ingress. Alert thresholds: `monitoring.alerts` in the values
  files (docs/MONITORING.md "Alerts").
- **No Kubernetes API access**: dedicated ServiceAccount, `automountServiceAccountToken: false`
  on both the ServiceAccount and the pod, and no Role/RoleBinding at all.
- **Rollouts without 502s**: `preStop` sleeps `preStopSleepSeconds` (5 s) so Traefik drops the
  endpoint before the pod stops (`maxUnavailable: 0`, `/ready` gates the new pod).

## Image tags

`fireguard-api:v<N>` where N is the MLflow registry version of `fireguard-detector`
(`dev` = a local, unregistered model). `fireguard-drift:v<N>` (same N, built and published
alongside when the model has a drift reference) carries that version's reference; the
CronJob uses `drift.image.tag`, empty = `image.tag`. The model is baked into the image; `/metadata`
reports `model_version` `N` (or `dev`). `vN` tags are immutable everywhere: the build refuses
to rebuild one, `publish_image.ps1` refuses to overwrite one in the registry.

## Release flow

```powershell
.\scripts\build_image.ps1 -Ref champion          # -> fireguard-api:v7 (built, scanned, smoke-tested)
.\scripts\publish_image.ps1 -Tag v7              # -> localhost:5005/fireguard-api:v7

.\scripts\release.ps1 -Env staging -Tag v7       # edits values-staging.yaml, prints git/PR commands
#   commit on a branch, PR, merge into main -> Argo CD syncs staging (~1 min)
.\scripts\smoke_test_env.ps1 -Env staging        # /health, /ready; 401 without key; /metadata = v7, POST /predict with key

.\scripts\release.ps1 -Env prod -Tag v7          # refuses unless staging has v7 AND its smoke test passes
#   commit on a branch, PR, merge -> Argo CD syncs prod
.\scripts\smoke_test_env.ps1 -Env prod
```

`release.ps1` only edits the values file (comments are kept); it never commits or pushes.
It prints the exact `git` / `gh pr create` commands and the rollback command for that release.

## Rollback

The canonical rollback is a Git revert of the release commit (through a PR, like any change):

```powershell
git switch -c rollback/prod-v7 origin/main
git revert --no-edit $(git log origin/main -1 --format=%H --fixed-strings --grep "release(prod): fireguard-api v7")
git push -u origin rollback/prod-v7; gh pr create --base main --title "rollback(prod): fireguard-api v7"
```

Once merged, Argo CD syncs the previous tag (still in the registry: tags are never deleted).

History of what Argo CD deployed (Git revision per sync):

```powershell
argocd app history fireguard-prod
kubectl -n argocd get application fireguard-prod -o jsonpath='{.status.history}'
```

`argocd app rollback fireguard-prod <id>` exists but is refused while automated sync is on, and
if you disable auto-sync to use it, the cluster no longer matches `main`: the next re-enable of
auto-sync (or `selfHeal`) puts back whatever `main` says. It is an emergency lever only; the
Git revert keeps Git, the cluster and the audit trail consistent.

## Validating the chart without Argo CD

```powershell
helm lint deploy/helm/fireguard-api --strict -f deploy/helm/fireguard-api/values-staging.yaml
helm template fireguard-api deploy/helm/fireguard-api -n staging -f deploy/helm/fireguard-api/values-staging.yaml |
    kubectl apply --dry-run=server -n staging -f -
```

A direct `helm upgrade --install` is fine for a one-off test, but `helm uninstall` it
afterwards: Argo CD must stay the only deployer of `staging` and `prod`.
