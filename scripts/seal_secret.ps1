# Seal the FireGuard API key of an environment into deploy/helm/fireguard-api/values-<env>.yaml.
#   .\scripts\seal_secret.ps1 -Env staging            reuse the key in -SecretsDir (or create one)
#   .\scripts\seal_secret.ps1 -Env prod -Rotate       new random key, re-sealed
# The plaintext key lives only in -SecretsDir (outside the repo, current user only). The values
# file gets kubeseal ciphertext (apiKey.sealed, strict scope: SealedSecret "fireguard-api" in
# namespace <env>), which is safe to commit. It is sealed with the BACKED-UP certificate
# (scripts\cluster.ps1 backup-key), so it stays decryptable after the cluster is recreated.
# It edits the file only (comments kept) and prints the git/PR commands; it never commits.
param(
    [Parameter(Mandatory = $true)][ValidateSet("staging", "prod")][string]$Env,
    [switch]$Rotate,
    [string]$SecretsDir = "C:\mlops\secrets",
    [string]$KeyDir = "C:\mlops\sealed-secrets"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$chartRel = "deploy/helm/fireguard-api"
$secretName = "fireguard-api"   # = the chart's fullname for release fireguard-api
$cert = Join-Path $KeyDir "tls.crt"
$keyFile = Join-Path $SecretsDir "fireguard-api-key-$Env.txt"
$valuesFile = Join-Path $root "$chartRel\values-$Env.yaml"
$utf8 = New-Object System.Text.UTF8Encoding($false)

# The top-level "apiKey:" block and its "  sealed: ..." line (value in group 2).
$sealedLine = '(?m)(^apiKey:[ \t]*\r?\n(?:[ \t]+.*\r?\n)*?[ \t]+sealed:[ \t]*)(\S*)'

function New-ApiKey {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")
}

try {
    if (-not (Test-Path $cert)) {
        throw "$cert missing: back up the cluster's sealing key first (scripts\cluster.ps1 backup-key)"
    }
    # The backup must be the key the cluster uses, or the SealedSecret would never unseal.
    $ErrorActionPreference = "Continue"
    $live = & kubeseal --fetch-cert 2>$null
    $ErrorActionPreference = "Stop"
    if ($LASTEXITCODE) {
        Write-Host "warning: controller unreachable; sealing offline with $cert"
    }
    elseif ((($live -join "") -replace '\s', '') -ne ((Get-Content -Raw $cert) -replace '\s', '')) {
        throw "the cluster's sealing certificate differs from $cert (scripts\cluster.ps1 restore-key)"
    }

    New-Item -ItemType Directory -Force $SecretsDir | Out-Null
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    icacls $SecretsDir /inheritance:r /grant:r "*${sid}:(OI)(CI)F" | Out-Null
    if ($LASTEXITCODE) { throw "icacls failed on $SecretsDir" }

    $action = "reused"
    if ($Rotate -or -not (Test-Path $keyFile)) {
        $action = if (Test-Path $keyFile) { "rotated" } else { "created" }
        [IO.File]::WriteAllText($keyFile, (New-ApiKey), $utf8)   # no trailing newline: --raw seals bytes as is
    }
    Write-Host "ok   API key $action ($keyFile)"

    $sealed = & kubeseal --raw --scope strict --namespace $Env --name $secretName --cert $cert --from-file $keyFile
    if ($LASTEXITCODE -or -not $sealed) { throw "kubeseal failed" }
    $sealed = ($sealed | Out-String).Trim()

    $text = [IO.File]::ReadAllText($valuesFile)
    if ([regex]::IsMatch($text, $sealedLine)) {
        $updated = [regex]::new($sealedLine).Replace($text, { param($m) $m.Groups[1].Value + $sealed }, 1)
    }
    else {
        $nl = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
        $block = "# API key (X-API-Key), sealed by scripts/seal_secret.ps1 for namespace $Env; plaintext in $keyFile.$nl" +
            "apiKey:$nl  sealed: $sealed$nl"
        $updated = $text.TrimEnd() + $nl + $nl + $block
    }
    [IO.File]::WriteAllText($valuesFile, $updated, $utf8)
    if ([regex]::Match([IO.File]::ReadAllText($valuesFile), $sealedLine).Groups[2].Value -ne $sealed) {
        throw "failed to write apiKey.sealed into $valuesFile"
    }
    Write-Host "ok   values-$Env.yaml: apiKey.sealed updated ($($sealed.Length) chars of ciphertext)"

    $branch = "secret/$Env-api-key"
    $message = "chore($Env): seal the fireguard-api API key"
    Write-Host @"

Next steps (Argo CD applies the SealedSecret ~1 min after the merge; the pods roll):
  git switch -c $branch
  git add $chartRel/values-$Env.yaml
  git commit -m "$message"
  git push -u origin $branch
  gh pr create --base main --head $branch --title "$message" --body "Ciphertext only (kubeseal, strict scope)."

Clients send the header X-API-Key with the content of $keyFile.
After the merge, verify:
  .\scripts\smoke_test_env.ps1 -Env $Env
"@
}
catch {
    Write-Host "seal_secret FAILED: $_"
    exit 1
}
