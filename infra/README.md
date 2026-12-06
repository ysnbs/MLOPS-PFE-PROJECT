# Local platform (infra/)

`scripts\cluster.ps1 up` builds, on Docker Desktop:

| What | Where |
|---|---|
| k3d cluster `fireguard` (k3s `v1.35.5-k3s1`, 1 server + 1 agent) | `infra/k3d/cluster.yaml` |
| Image registry `fireguard-registry` | host `localhost:5005` (push), nodes `fireguard-registry:5005` (pull) |
| Traefik ingress (bundled with k3s) | `http://localhost:8080` (+ `Host:` header) |
| Kubernetes API | `https://127.0.0.1:6550`, context `k3d-fireguard` |
| Namespaces `staging`, `prod` (quota, limit range, PSA `restricted`), `argocd` | `infra/terraform/platform/namespaces.tf` |
| Sealed Secrets controller (chart `2.22.0`, controller `0.41.2`) in `kube-system` | `infra/terraform/platform/sealed-secrets.tf` |
| Argo CD (argo-cd chart `10.19.1`) + bootstrap project + root app, `default` project locked | `infra/terraform/platform/argocd.tf` |
| Monitoring in `monitoring` (PSA `restricted`): kube-prometheus-stack `94.5.0` (Prometheus, Alertmanager, Grafana, operator, kube-state-metrics), Loki `7.7.0` single binary, Alloy `1.16.0`, Pushgateway `3.11.2`, FireGuard dashboard; node-exporter alone in `node-exporter` (PSA `privileged`) | `infra/terraform/platform/monitoring.tf`, `values/`, `dashboards/` |

```powershell
.\scripts\cluster.ps1 up           # terraform init/apply: cluster, then platform (+ sealing key restore/backup)
.\scripts\cluster.ps1 status       # nodes, namespaces, Argo CD pods/apps, sealing keys, container CPU/RAM
.\scripts\cluster.ps1 down         # destroy in reverse order (deletes the cluster and registry)
.\scripts\cluster.ps1 backup-key   # export the Sealed Secrets key to C:\mlops\sealed-secrets
.\scripts\cluster.ps1 restore-key  # load it back into a running cluster, restart the controller
```

Monitoring access (Grafana, Prometheus, Alertmanager, Loki), alerts and the drift job:
[docs/MONITORING.md](../docs/MONITORING.md).

Prerequisites: Docker Desktop (Linux containers), terraform 1.17, k3d 5.9, kubectl, helm,
kubeseal 0.41.
`k3d` also merges the context `k3d-fireguard` into `~/.kube/config` and switches to it.

## Design

- **Two root stacks.** `cluster` creates the cluster and writes `cluster/kubeconfig.yaml`;
  `platform` reads it through `terraform_remote_state` (local backend). Configuring the
  kubernetes/helm providers from a cluster created in the same apply is the documented
  anti-pattern (providers are configured before the cluster exists, plans break on recreate).
- **k3d via `terraform_data` + `local-exec`, not a provider.** The registry's k3d providers
  (`pvotal-tech/k3d` 0.0.7, 2023; `SneakyBugs/k3d` 1.0.1, 2022; `nikhilsbhat/k3d` 0.0.2, 2023;
  `moio/k3d` 0.0.12, Feb 2025) are all pre-1.0 or stale for 2+ years. The k3d CLI with a
  declarative config file is the maintained interface; Terraform owns the lifecycle (create,
  delete on destroy, replace when `cluster.yaml` changes). Create is idempotent
  (`k3d cluster get || k3d cluster create`), and `cluster.ps1 up` replaces the resource if
  the cluster was deleted outside Terraform. The cluster stack therefore has no provider
  and no `.terraform.lock.hcl`.
- **Pinned versions.** Providers `hashicorp/kubernetes = 3.5.0`, `hashicorp/helm = 3.3.0`
  (lock file with windows/linux/darwin hashes, committed), charts `argo-cd 10.19.1`
  (Argo CD v3.6.3), `argocd-apps 2.0.10` and `sealed-secrets 2.22.0` (controller 0.41.2 =
  kubeseal 0.41.2; repo `https://bitnami.github.io/sealed-secrets`, the project moved from
  `bitnami-labs`, whose old Pages URL now returns 404), image `rancher/k3s:v1.35.5-k3s1`.
- **App-of-apps.** Terraform creates only a `fireguard-bootstrap` AppProject (may manage just
  `Application`/`AppProject` objects in `argocd`, source = this repo) and the root Application
  `fireguard-root` → `deploy/argocd/apps` on `main`. The `fireguard` AppProject and the
  staging/prod Applications live in Git, so changing them is itself a reviewed GitOps change.
  Both are rendered with the `argocd-apps` chart (a helm_release), so no Argo CD CRD has to
  exist at plan time (which `kubernetes_manifest` would require).
- **Laptop sizing.** Argo CD without Dex, notifications or the ApplicationSet controller
  (replicas 0); every Argo CD container (incl. the redis-secret-init hook Job) and the
  sealed-secrets controller have requests and limits. The k3s-bundled components (Traefik,
  CoreDNS, metrics-server, local-path, svclb) are k3s' own and keep k3s' defaults. Quota per namespace fits a rolling update
  (`maxSurge: 1`) of 1 (staging) / 2 (prod) API pods of 500m/1Gi request, 2 CPU/2Gi limit.
- **Monitoring, lean.** One replica of everything, no HA; short retention (Prometheus 3 days /
  3 GB on a 4 Gi volume, Loki 72 h on 2 Gi); requests and limits on every container (plus a
  limit range in `monitoring`); Grafana without persistence (datasources and the dashboard are
  provisioned: a ConfigMap labelled `grafana_dashboard=1` read by the sidecar); the
  control-plane scrapes k3s does not expose (etcd, scheduler, controller-manager, proxy) are
  off. Grafana's admin password is generated by the chart into the Secret
  `monitoring/grafana` (never in Git or the Terraform values; output
  `grafana_admin_password_command`). Alloy is a single Deployment that reads pod logs of
  `staging` and `prod` through the Kubernetes API (Roles in those two namespaces only, no
  hostPath, no DaemonSet), so `monitoring` stays `restricted`. node-exporter needs the host
  network/PID and hostPath, hence its own `privileged` namespace. The operator's admission
  webhooks are off (no cert-manager or patch Jobs). Alertmanager has a `null` receiver until
  a real one is configured (docs/MONITORING.md "Notifications").
- **CRDs before the apps.** The chart's ServiceMonitor/PrometheusRule need the
  kube-prometheus-stack CRDs: apply this stack before merging chart changes that enable
  `monitoring` (otherwise Argo CD reports the apps OutOfSync/failed until the CRDs exist).
- **No finalizers** on the Argo CD Applications, so `cluster.ps1 down` never hangs on a
  cascade delete (the cluster is deleted anyway).

## Sealed Secrets

The API key of each environment is committed as kubeseal ciphertext (`apiKey.sealed` in
`deploy/helm/fireguard-api/values-<env>.yaml`, written by `scripts\seal_secret.ps1`). Only
the controller's private key can decrypt it, so that key must outlive the cluster:
`cluster.ps1 down` deletes the cluster, and a controller that starts without a key generates a
new one, which cannot decrypt anything already in Git.

**Bring-your-own key, kept outside Git and outside the Terraform state:**

| Step | What happens |
|---|---|
| First `cluster.ps1 up` ever (no `C:\mlops\sealed-secrets\tls.crt`) | the controller generates a key; `up` then exports it (`backup-key`) |
| Every later `up` (new cluster) | before the platform stack installs the controller, `up` creates the Secret `kube-system/sealed-secrets-key-backup` (type `kubernetes.io/tls`, label `sealedsecrets.bitnami.com/sealed-secrets-key=active`) from the backup; the controller adopts it at startup and generates nothing |
| `up` on a running cluster | no-op if the cluster already has the backed-up key |
| `down` | backs the key up first if no backup exists yet |

Why not Terraform (`kubernetes_secret_v1` reading the files): the private key would be stored
in `terraform.tfstate`. Why not generate it on Windows: `openssl` is not guaranteed to be
installed, and .NET Framework (PowerShell 5.1) has no PEM key export; the controller's own key
generation (RSA 4096, 10-year self-signed certificate) is the reference.
Automatic key renewal is off (`keyrenewperiod: 0`), so the single backed-up key covers every
SealedSecret; rotate on purpose (delete the key Secret, restart the controller, `backup-key`,
re-seal both envs with `seal_secret.ps1`). `seal_secret.ps1` seals with the **backup**
certificate and refuses if the cluster's certificate differs.

The directory is ACL-restricted to the current user (`icacls`, no inheritance). `tls.key`
decrypts every SealedSecret in the repo: never commit it; keep a second copy somewhere safe
(password manager, encrypted USB) if the laptop matters.

```powershell
.\scripts\cluster.ps1 backup-key        # cluster -> C:\mlops\sealed-secrets\tls.crt, tls.key (older differing backup kept as *.bak)
.\scripts\cluster.ps1 restore-key       # C:\mlops\sealed-secrets -> kube-system Secret, controller restarted
kubectl -n kube-system get secret -l sealedsecrets.bitnami.com/sealed-secrets-key   # keys in the cluster
kubeseal --fetch-cert                     # the active certificate (compare with tls.crt)
```

Manual restore (what `restore-key` does), e.g. on another machine:

```powershell
kubectl -n kube-system create secret tls sealed-secrets-key-backup --cert C:\mlops\sealed-secrets\tls.crt --key C:\mlops\sealed-secrets\tls.key
kubectl -n kube-system label secret sealed-secrets-key-backup sealedsecrets.bitnami.com/sealed-secrets-key=active
kubectl -n kube-system rollout restart deploy/sealed-secrets-controller
```

## Argo CD least privilege

- The built-in `default` AppProject is locked (no source repo, no destination, no cluster kind,
  every namespaced kind blacklisted): `manifests/argocd-default-project.yaml`, applied by
  `terraform_data.argocd_default_project` with `kubectl apply --server-side --force-conflicts`
  after each Argo CD install/upgrade. Server-side apply is required: Argo CD creates `default`
  with `'*'` lists, and only a forced server-side apply of explicit empty lists replaces them
  (Helm adoption and client-side apply leave them in place).
- `fireguard-bootstrap` may only manage `Application`/`AppProject` in `argocd`; `fireguard`
  (in Git) only the chart's kinds in `staging`/`prod` (see `deploy/README.md`).
- RBAC (`argocd-rbac-cm`): `policy.default: role:readonly`; `admin` stays admin. Local account
  `deployer` (login only, no API key) may `get` and `sync` apps of the `fireguard` project and
  nothing else. It has no password until you set one:

```powershell
argocd login localhost:8081 --username admin --insecure --grpc-web
argocd account update-password --account deployer --current-password <admin password>
argocd admin settings rbac can deployer sync applications fireguard/fireguard-staging --namespace argocd   # Yes
argocd admin settings rbac can deployer delete applications fireguard/fireguard-staging --namespace argocd # No
```

## Argo CD

```powershell
kubectl port-forward svc/argocd-server -n argocd 8081:443     # http://localhost:8081, user admin
# initial admin password:
[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String((kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}')))
argocd login localhost:8081 --username admin --insecure --grpc-web
kubectl -n argocd get applications
```

The server runs with `server.insecure: true` (plain HTTP behind the port-forward): local use only.
Git is polled every ~60 s (`timeout.reconciliation`); there is no webhook into a laptop.

## Troubleshooting

- Cluster creation times out on a slow network (`context deadline exceeded`): pre-pull
  `docker pull rancher/k3s:v1.35.5-k3s1` and `ghcr.io/k3d-io/k3d-proxy:5.9.0`, then `up` again.
- Host port 8080, 5005 or 6550 in use: free it, or change `infra/k3d/cluster.yaml`
  (and the matching variables of the cluster stack).
