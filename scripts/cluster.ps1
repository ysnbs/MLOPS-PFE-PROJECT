# Local FireGuard platform (k3d cluster + registry, namespaces, Sealed Secrets, Argo CD + root app).
#   .\scripts\cluster.ps1 up           terraform init/apply: infra/terraform/cluster, then platform
#                                       (restores the sealing key from -KeyDir first, or backs up a new one)
#   .\scripts\cluster.ps1 down         terraform destroy in reverse order (deletes the cluster)
#   .\scripts\cluster.ps1 status       nodes, namespaces, Argo CD pods and applications
#   .\scripts\cluster.ps1 backup-key   export the active Sealed Secrets key to -KeyDir
#   .\scripts\cluster.ps1 restore-key  load the key from -KeyDir into the cluster, restart the controller
param(
    [Parameter(Mandatory = $true)][ValidateSet("up", "down", "status", "backup-key", "restore-key")][string]$Action,
    # Outside the repo: tls.key decrypts every committed SealedSecret. Never commit it.
    [string]$KeyDir = "C:\mlops\sealed-secrets"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$stacks = @("cluster", "platform") | ForEach-Object { Join-Path $root "infra\terraform\$_" }
$clusterName = "fireguard"
$context = "k3d-$clusterName"

# Sealed Secrets controller (kube-system, kubeseal's default name) and its key Secrets.
$ssNamespace = "kube-system"
$ssController = "sealed-secrets-controller"
$ssKeyLabel = "sealedsecrets.bitnami.com/sealed-secrets-key"
$keyCrt = Join-Path $KeyDir "tls.crt"
$keyKey = Join-Path $KeyDir "tls.key"

function Invoke-Terraform([string]$Dir, [string[]]$TfArgs) {
    & terraform "-chdir=$Dir" @TfArgs
    if ($LASTEXITCODE) { throw "terraform $($TfArgs -join ' ') failed in $Dir" }
}

function Test-Cluster {
    $ErrorActionPreference = "Continue"
    k3d cluster get $clusterName 2>&1 | Out-Null
    return $LASTEXITCODE -eq 0
}

# The key Secrets in the cluster (the controller decrypts with any of them, seals with the newest).
function Get-SealingKeys {
    $json = kubectl --context $context -n $ssNamespace get secret -l "$ssKeyLabel=active" -o json
    if ($LASTEXITCODE) { throw "cannot list the sealing keys in $ssNamespace" }
    return @(($json | Out-String | ConvertFrom-Json).items | Sort-Object { [datetime]$_.metadata.creationTimestamp })
}

function ConvertFrom-Base64Text([string]$Value) {
    return [Text.Encoding]::ASCII.GetString([Convert]::FromBase64String($Value)).Trim()
}

# Only the current user (and nothing inherited) may read the key directory.
function Protect-Directory([string]$Dir) {
    New-Item -ItemType Directory -Force $Dir | Out-Null
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    icacls $Dir /inheritance:r /grant:r "*${sid}:(OI)(CI)F" | Out-Null
    if ($LASTEXITCODE) { throw "icacls failed on $Dir" }
}

function Test-Controller {
    $ErrorActionPreference = "Continue"
    kubectl --context $context -n $ssNamespace get deploy $ssController 2>&1 | Out-Null
    return $LASTEXITCODE -eq 0
}

function Backup-SealingKey {
    $keys = Get-SealingKeys
    if (-not $keys) { throw "no Sealed Secrets key in $ssNamespace (is the controller installed?)" }
    if ($keys.Count -gt 1) {
        Write-Host ("warning: $($keys.Count) sealing keys in the cluster; backing up the newest " +
            "($($keys[-1].metadata.name)). SealedSecrets sealed with an older key need that key too.")
    }
    $newest = $keys[-1]
    $crt = ConvertFrom-Base64Text $newest.data.'tls.crt'
    Protect-Directory $KeyDir
    if ((Test-Path $keyCrt) -and ((Get-Content -Raw $keyCrt).Trim() -ne $crt)) {
        $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        Move-Item $keyCrt "$keyCrt.$stamp.bak"; Move-Item $keyKey "$keyKey.$stamp.bak" -ErrorAction SilentlyContinue
        Write-Host "warning: the previous backup differed; kept it as *.$stamp.bak"
    }
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($keyCrt, $crt + "`n", $utf8)
    [IO.File]::WriteAllText($keyKey, (ConvertFrom-Base64Text $newest.data.'tls.key') + "`n", $utf8)
    Write-Host "ok   sealing key $($newest.metadata.name) backed up to $KeyDir (tls.crt, tls.key)"
}

# Load the backed-up key unless the cluster already has it. Run before the controller is
# installed (it adopts labelled key Secrets at startup); with -Restart, also restarts a running one.
function Restore-SealingKey([switch]$Restart) {
    if (-not ((Test-Path $keyCrt) -and (Test-Path $keyKey))) { return $false }
    $crt = (Get-Content -Raw $keyCrt).Trim()
    $keys = Get-SealingKeys
    if ($keys | Where-Object { (ConvertFrom-Base64Text $_.data.'tls.crt') -eq $crt }) {
        Write-Host "ok   sealing key from $KeyDir is already in the cluster"
        return $true
    }
    if ($keys) { Write-Host "warning: the cluster has other sealing keys ($($keys.metadata.name -join ', ')); adding the backup" }
    $b64 = { param($Path) [Convert]::ToBase64String([IO.File]::ReadAllBytes($Path)) }
    $manifest = @{
        apiVersion = "v1"; kind = "Secret"; type = "kubernetes.io/tls"
        metadata   = @{ name = "sealed-secrets-key-backup"; namespace = $ssNamespace; labels = @{ $ssKeyLabel = "active" } }
        data       = @{ "tls.crt" = (& $b64 $keyCrt); "tls.key" = (& $b64 $keyKey) }
    } | ConvertTo-Json -Depth 5
    $manifest | kubectl --context $context apply -f - | Out-Host
    if ($LASTEXITCODE) { throw "failed to create the sealing key Secret" }
    # A running controller only reads key Secrets at startup.
    if ($Restart -and (Test-Controller)) {
        kubectl --context $context -n $ssNamespace rollout restart deploy/$ssController | Out-Host
        kubectl --context $context -n $ssNamespace rollout status deploy/$ssController --timeout=120s | Out-Host
        if ($LASTEXITCODE) { throw "the sealed-secrets controller did not restart" }
    }
    Write-Host "ok   sealing key restored from $KeyDir"
    return $true
}

function Show-Status {
    if (-not (Test-Cluster)) { Write-Host "Cluster $clusterName is not running."; return }
    kubectl --context $context get nodes -o wide
    kubectl --context $context get ns -L env -L pod-security.kubernetes.io/enforce
    kubectl --context $context -n argocd get pods
    kubectl --context $context -n $ssNamespace get deploy $ssController
    kubectl --context $context -n $ssNamespace get secret -l $ssKeyLabel
    kubectl --context $context -n argocd get appprojects
    kubectl --context $context -n argocd get applications
    docker stats --no-stream --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}" `
        (docker ps --filter "name=k3d-$clusterName" --filter "name=fireguard-registry" --format "{{.Names}}")
}

try {
    switch ($Action) {
        "up" {
            $restored = $false
            foreach ($dir in $stacks) {
                Invoke-Terraform $dir @("init", "-input=false")
                $apply = @("apply", "-input=false", "-auto-approve")
                # The cluster was deleted outside Terraform: recreate it instead of trusting the state.
                if ((Split-Path -Leaf $dir) -eq "cluster" -and (Test-Path (Join-Path $dir "terraform.tfstate")) -and
                    -not (Test-Cluster)) {
                    $inState = & terraform "-chdir=$dir" state list
                    if ($inState -contains "terraform_data.cluster") { $apply += "-replace=terraform_data.cluster" }
                }
                # Before the platform stack installs the controller: give it the durable key.
                if ((Split-Path -Leaf $dir) -eq "platform") { $restored = Restore-SealingKey -Restart }
                Invoke-Terraform $dir $apply
            }
            # First bring-up ever: back up the key the controller just generated.
            if (-not $restored) { Backup-SealingKey }
            Show-Status
            Write-Host "`nArgo CD: kubectl port-forward svc/argocd-server -n argocd 8081:443  ->  http://localhost:8081 (admin)"
            Write-Host "Admin password command: $(& terraform "-chdir=$($stacks[1])" output -raw argocd_admin_password_command)"
        }
        "down" {
            # Never lose the only copy of the sealing key with the cluster.
            if ((Test-Cluster) -and -not (Test-Path $keyCrt)) {
                try { Backup-SealingKey } catch { Write-Host "warning: no sealing key backed up: $_" }
            }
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
        "backup-key" { Backup-SealingKey }
        "restore-key" {
            if (-not (Restore-SealingKey -Restart)) { throw "no backup in $KeyDir (tls.crt, tls.key)" }
        }
    }
}
catch {
    Write-Host "cluster.ps1 $Action FAILED: $_"
    exit 1
}
