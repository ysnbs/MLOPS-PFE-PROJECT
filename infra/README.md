# Local platform (infra/)

`scripts\cluster.ps1 up` builds, on Docker Desktop:

| What | Where |
|---|---|
| k3d cluster `fireguard` (k3s `v1.35.5-k3s1`, 1 server + 1 agent) | `infra/k3d/cluster.yaml` |
| Image registry `fireguard-registry` | host `localhost:5005` (push), nodes `fireguard-registry:5005` (pull) |
| Traefik ingress (bundled with k3s) | `http://localhost:8080` (+ `Host:` header) |
| Kubernetes API | `https://127.0.0.1:6550`, context `k3d-fireguard` |
| Namespaces `staging`, `prod` (quota, limit range, PSA `restricted`), `argocd` | `infra/terraform/platform/namespaces.tf` |
| Argo CD (argo-cd chart `10.19.1`) + bootstrap project + root app | `infra/terraform/platform/argocd.tf` |

```powershell
.\scripts\cluster.ps1 up       # terraform init/apply: cluster, then platform
.\scripts\cluster.ps1 status   # nodes, namespaces, Argo CD pods/apps, container CPU/RAM
.\scripts\cluster.ps1 down     # destroy in reverse order (deletes the cluster and registry)
```

Prerequisites: Docker Desktop (Linux containers), terraform 1.17, k3d 5.9, kubectl, helm.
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
  (Argo CD v3.6.3) and `argocd-apps 2.0.10`, image `rancher/k3s:v1.35.5-k3s1`.
- **App-of-apps.** Terraform creates only a `fireguard-bootstrap` AppProject (may manage just
  `Application`/`AppProject` objects in `argocd`, source = this repo) and the root Application
  `fireguard-root` → `deploy/argocd/apps` on `main`. The `fireguard` AppProject and the
  staging/prod Applications live in Git, so changing them is itself a reviewed GitOps change.
  Both are rendered with the `argocd-apps` chart (a helm_release), so no Argo CD CRD has to
  exist at plan time (which `kubernetes_manifest` would require).
- **Laptop sizing.** Argo CD without Dex, notifications or the ApplicationSet controller
  (replicas 0), small requests/limits. Quota per namespace fits a rolling update
  (`maxSurge: 1`) of 1 (staging) / 2 (prod) API pods of 500m/1Gi request, 2 CPU/2Gi limit.
- **No finalizers** on the Argo CD Applications, so `cluster.ps1 down` never hangs on a
  cascade delete (the cluster is deleted anyway).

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
