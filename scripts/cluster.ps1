# Local FireGuard platform (k3d cluster + registry, namespaces, Argo CD + root app).
#   .\scripts\cluster.ps1 up       terraform init/apply: infra/terraform/cluster, then platform
#   .\scripts\cluster.ps1 down     terraform destroy in reverse order (deletes the cluster)
#   .\scripts\cluster.ps1 status   nodes, namespaces, Argo CD pods and applications
param([Parameter(Mandatory = $true)][ValidateSet("up", "down", "status")][string]$Action)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$stacks = @("cluster", "platform") | ForEach-Object { Join-Path $root "infra\terraform\$_" }
$clusterName = "fireguard"
$context = "k3d-$clusterName"

function Invoke-Terraform([string]$Dir, [string[]]$TfArgs) {
    & terraform "-chdir=$Dir" @TfArgs
    if ($LASTEXITCODE) { throw "terraform $($TfArgs -join ' ') failed in $Dir" }
}

function Test-Cluster {
    $ErrorActionPreference = "Continue"
    k3d cluster get $clusterName 2>&1 | Out-Null
    return $LASTEXITCODE -eq 0
}

function Show-Status {
    if (-not (Test-Cluster)) { Write-Host "Cluster $clusterName is not running."; return }
    kubectl --context $context get nodes -o wide
    kubectl --context $context get ns -L env -L pod-security.kubernetes.io/enforce
    kubectl --context $context -n argocd get pods
    kubectl --context $context -n argocd get appprojects
    kubectl --context $context -n argocd get applications
    docker stats --no-stream --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}" `
        (docker ps --filter "name=k3d-$clusterName" --filter "name=fireguard-registry" --format "{{.Names}}")
}

try {
    switch ($Action) {
        "up" {
            foreach ($dir in $stacks) {
                Invoke-Terraform $dir @("init", "-input=false")
                $apply = @("apply", "-input=false", "-auto-approve")
                # The cluster was deleted outside Terraform: recreate it instead of trusting the state.
                if ((Split-Path -Leaf $dir) -eq "cluster" -and (Test-Path (Join-Path $dir "terraform.tfstate")) -and
                    -not (Test-Cluster)) {
                    $inState = & terraform "-chdir=$dir" state list
                    if ($inState -contains "terraform_data.cluster") { $apply += "-replace=terraform_data.cluster" }
                }
                Invoke-Terraform $dir $apply
            }
            Show-Status
            Write-Host "`nArgo CD: kubectl port-forward svc/argocd-server -n argocd 8081:443  ->  http://localhost:8081 (admin)"
            Write-Host "Admin password command: $(& terraform "-chdir=$($stacks[1])" output -raw argocd_admin_password_command)"
        }
        "down" {
            [array]::Reverse($stacks)
            foreach ($dir in $stacks) {
                # Without a cluster there is nothing to destroy in the platform stack: drop its state.
                if ((Split-Path -Leaf $dir) -eq "platform" -and -not (Test-Cluster)) {
                    Remove-Item (Join-Path $dir "terraform.tfstate*") -ErrorAction SilentlyContinue
                    continue
                }
                Invoke-Terraform $dir @("init", "-input=false")
                Invoke-Terraform $dir @("destroy", "-input=false", "-auto-approve")
            }
        }
        "status" { Show-Status }
    }
}
catch {
    Write-Host "cluster.ps1 $Action FAILED: $_"
    exit 1
}
