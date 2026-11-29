# Smoke-test a deployed environment through the k3d Traefik ingress (http://localhost:8080).
#   .\scripts\smoke_test_env.ps1 -Env staging            expects the tag in values-staging.yaml
#   .\scripts\smoke_test_env.ps1 -Env prod -Tag v7       expects v7 to be served
# Checks /health 200, /ready 200 (waits up to -ReadyTimeoutSeconds), both without a key;
# /metadata and /predict 401 without X-API-Key, then with the key from
# <SecretsDir>\fireguard-api-key-<env>.txt (scripts/seal_secret.ps1): /metadata model_version
# matches the tag (vN -> "N", dev -> "dev"), and POST /predict on a fixed fire test image.
param(
    [Parameter(Mandatory = $true)][ValidateSet("staging", "prod")][string]$Env,
    [ValidatePattern('^(v\d+|dev)$')][string]$Tag,
    [string]$IngressUrl = "http://localhost:8080",
    [int]$ReadyTimeoutSeconds = 120,
    [string]$SecretsDir = "C:\mlops\secrets"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$chart = Join-Path $root "deploy\helm\fireguard-api"
# A frozen test-set image whose label has a fire box (class 1); checked below.
$fireImage = Join-Path $root "data\fireguard\images\test\000995.jpg"
$fireLabel = Join-Path $root "data\fireguard\labels\test\000995.txt"
$fireClass = 1
$scratch = Join-Path ([IO.Path]::GetTempPath()) "fireguard-env-smoke-$PID"
$responseFile = Join-Path $scratch "response.json"
# The key goes to curl through a header file (-H @file), never on its command line.
$authHeader = Join-Path $scratch "auth-header.txt"

# image.<key> from a values file (the files are flat: "image:" then indented "key: value").
function Get-ImageValue([string]$File, [string]$Key) {
    $inImage = $false
    foreach ($line in Get-Content $File) {
        if ($line -match '^image:\s*$') { $inImage = $true; continue }
        if ($inImage -and $line -match '^\S') { break }
        if ($inImage -and $line -match "^\s+${Key}:\s*([^\s#]+)") { return $Matches[1] }
    }
    throw "image.$Key not found in $File"
}

function Send-Request([string]$Path, [string[]]$CurlArgs = @()) {
    $status = & curl.exe -s -o $responseFile -w "%{http_code}" -H "Host: $hostName" @CurlArgs "$IngressUrl$Path"
    $body = if (Test-Path $responseFile) { Get-Content -Raw $responseFile } else { "" }
    Remove-Item $responseFile -ErrorAction SilentlyContinue
    return @{ Status = [int]$status; Body = $body }
}

function Assert-Status($Response, [int]$Expected, [string]$What) {
    if ($Response.Status -ne $Expected) {
        throw "$What returned $($Response.Status), expected $Expected. Body: $($Response.Body)"
    }
    Write-Host "ok   $What -> $Expected"
}

New-Item -ItemType Directory -Force $scratch | Out-Null
try {
    $valuesFile = Join-Path $chart "values-$Env.yaml"
    if (-not $Tag) { $Tag = Get-ImageValue $valuesFile "tag" }
    $hostName = (Get-Content $valuesFile | Select-String -Pattern '^\s+host:\s*(\S+)').Matches.Groups[1].Value
    if (-not $hostName) { throw "ingress.host not found in $valuesFile" }
    $expectedVersion = $Tag -replace '^v', ''
    Write-Host "Smoke test $Env ($hostName via $IngressUrl), expecting $Tag (model_version $expectedVersion)"

    $keyFile = Join-Path $SecretsDir "fireguard-api-key-$Env.txt"
    if (-not (Test-Path $keyFile)) { throw "$keyFile missing (scripts\seal_secret.ps1 -Env $Env)" }
    $key = (Get-Content -Raw $keyFile).Trim()
    [IO.File]::WriteAllText($authHeader, "X-API-Key: $key", (New-Object System.Text.UTF8Encoding($false)))
    $withKey = @("-H", "@$authHeader")

    if (-not (Test-Path $fireImage)) { throw "$fireImage missing (dvc pull)" }
    $classes = Get-Content $fireLabel | ForEach-Object { ($_ -split '\s+')[0] }
    if ($classes -notcontains "$fireClass") { throw "$fireLabel has no class $fireClass box" }

    $deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
    do {
        $ready = Send-Request "/ready"
        if ($ready.Status -eq 200) { break }
        Start-Sleep -Seconds 3
    } while ((Get-Date) -lt $deadline)
    Assert-Status $ready 200 "GET /ready"
    Assert-Status (Send-Request "/health") 200 "GET /health"

    Assert-Status (Send-Request "/metadata") 401 "GET /metadata without X-API-Key"
    Assert-Status (Send-Request "/predict" @("-F", "file=@$fireImage")) 401 "POST /predict without X-API-Key"
    Assert-Status (Send-Request "/metadata" @("-H", "X-API-Key: wrong-key")) 401 "GET /metadata with a wrong key"

    $metadata = Send-Request "/metadata" $withKey
    Assert-Status $metadata 200 "GET /metadata with X-API-Key"
    $info = $metadata.Body | ConvertFrom-Json
    if ($info.auth_required -ne $true) { throw "/metadata auth_required is '$($info.auth_required)', expected true" }
    $served = $info.model_version
    if ($served -ne $expectedVersion) { throw "/metadata model_version is '$served', expected '$expectedVersion'" }
    Write-Host "ok   /metadata model_version = $served, auth_required = true"

    $prediction = Send-Request "/predict" ($withKey + @("-F", "file=@$fireImage"))
    Assert-Status $prediction 200 "POST /predict $(Split-Path -Leaf $fireImage) with X-API-Key"
    $result = $prediction.Body | ConvertFrom-Json
    $fields = "detections", "alert", "threshold", "image_width", "image_height", "inference_ms", "model_version"
    $missing = $fields | Where-Object { $result.PSObject.Properties.Name -notcontains $_ }
    if ($missing) { throw "/predict response lacks $($missing -join ', ')" }
    if ($result.model_version -ne $expectedVersion) { throw "/predict model_version is '$($result.model_version)'" }
    Write-Host ("     detections={0} alert={1} inference_ms={2}" -f $result.detections.Count, $result.alert, $result.inference_ms)
    Write-Host "Smoke test passed: $Env serves $Tag"
}
catch {
    Write-Host "Smoke test FAILED ($Env): $_"
    exit 1
}
finally {
    Remove-Item -Recurse -Force $scratch -ErrorAction SilentlyContinue
}
