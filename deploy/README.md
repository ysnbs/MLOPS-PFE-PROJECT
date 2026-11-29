# Deployment (GitOps with Argo CD)

Git (`main`) is the source of truth. Argo CD (installed by `infra/`, see `infra/README.md`)
watches `main` and keeps two environments in sync with it:

| App | Namespace | Values | URL (via Traefik, host port 8080) |
|---|---|---|---|
| `fireguard-staging` | `staging` | `deploy/helm/fireguard-api/values-staging.yaml` (1 replica) | `http://staging.fireguard.localhost:8080` |
| `fireguard-prod` | `prod` | `deploy/helm/fireguard-api/values-prod.yaml` (2 replicas + PDB) | `http://fireguard.localhost:8080` |

`*.localhost` resolves to 127.0.0.1 in browsers; with curl send the header:
`curl.exe -H "Host: staging.fireguard.localhost" http://localhost:8080/ready`.

```
deploy/
  helm/fireguard-api/        chart: Deployment, Service, ServiceAccount, Ingress, PDB (replicas > 1)
    values.yaml              safe defaults
    values-staging.yaml      image.repository + image.tag for staging (edited by release.ps1)
    values-prod.yaml         same for prod
  argocd/apps/               synced by the root app "fireguard-root" (app-of-apps)
    project.yaml             AppProject fireguard: this repo only -> staging, prod; no cluster-scoped kinds
    fireguard-staging.yaml   Application: main, deploy/helm/fireguard-api, values-staging.yaml
    fireguard-prod.yaml      Application: main, deploy/helm/fireguard-api, values-prod.yaml
```

Both Applications sync automatically (`prune`, `selfHeal`), never create namespaces
(Terraform owns them with their quota, limit range and Pod Security `restricted` label), and
keep 10 revisions of history.

## Image tags

`fireguard-api:v<N>` where N is the MLflow registry version of `fireguard-detector`
(`dev` = a local, unregistered model). The model is baked into the image; `/metadata`
reports `model_version` `N` (or `dev`). `vN` tags are immutable everywhere: the build refuses
to rebuild one, `publish_image.ps1` refuses to overwrite one in the registry.

## Release flow

```powershell
.\scripts\build_image.ps1 -Ref champion          # -> fireguard-api:v7 (built, scanned, smoke-tested)
.\scripts\publish_image.ps1 -Tag v7              # -> localhost:5005/fireguard-api:v7

.\scripts\release.ps1 -Env staging -Tag v7       # edits values-staging.yaml, prints git/PR commands
#   commit on a branch, PR, merge into main -> Argo CD syncs staging (~1 min)
.\scripts\smoke_test_env.ps1 -Env staging        # /health, /ready, /metadata = v7, POST /predict (fire image)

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
