# Build, scan and smoke-test the API image for one model:
#   .\scripts\build_image.ps1 -Ref champion|candidate|<version>|local
# Tags: fireguard-api:v<version> (immutable: refuses to rebuild an existing tag) or
# fireguard-api:dev for -Ref local. Any failure removes the new tags and exits 1.
# When the export has a drift reference (release.json drift_reference_sha256), the drift job
# image fireguard-drift:<same tag> is built and scanned too (Dockerfile target drift).
# -ApiKey (optional): also smoke-test with API-key auth enabled.
param([Parameter(Mandatory = $true)][string]$Ref, [string]$ApiKey = "")
# Not "Stop": PowerShell 5.1 would turn native stderr (docker/trivy progress) into errors when
# output is redirected. Every native call checks $LASTEXITCODE; cmdlets use -ErrorAction Stop.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root "venv\Scripts\python.exe"
$trivy = "aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb"
$trivyCache = "C:\mlops\trivy-cache"

function Invoke-Trivy([string[]]$TrivyArgs) {
    New-Item -ItemType Directory -Force -ErrorAction Stop $trivyCache | Out-Null
    docker run --rm -e TRIVY_NO_PROGRESS=true -v //var/run/docker.sock:/var/run/docker.sock -v "${trivyCache}:/root/.cache/trivy" `
        -v "${root}:/src:ro" -w /src $trivy @TrivyArgs
    if ($LASTEXITCODE) { throw "trivy $($TrivyArgs[0]) found HIGH/CRITICAL issues (or failed)" }
}

Push-Location $root
$image = $null
$driftImage = $null
try {
    $version = (& $python main.py export-model --ref $Ref | Select-Object -Last 1)
    if ($LASTEXITCODE) { throw "export-model --ref $Ref failed" }
    $version = "$version".Trim()
    $tag = if ($Ref -eq "local") { "dev" } else { "v$version" }
    if ($tag -ne "dev") {
        foreach ($repository in "fireguard-api", "fireguard-drift") {
            if (docker images -q "${repository}:$tag") { throw "${repository}:$tag already exists; image tags are immutable" }
        }
    }

    $image = "fireguard-api:$tag"
    docker build --target model --build-arg "MODEL_VERSION=$version" -t $image .
    if ($LASTEXITCODE) { throw "docker build failed" }

    Invoke-Trivy @("image", "--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--ignore-unfixed",
        "--exit-code", "1", "--ignorefile", ".trivyignore.yaml", $image)
    Invoke-Trivy @("config", "--severity", "HIGH,CRITICAL", "--exit-code", "1", "Dockerfile")

    & (Join-Path $PSScriptRoot "smoke_test_container.ps1") -Image $image -ApiKey $ApiKey
    if ($LASTEXITCODE) { throw "smoke test failed" }
    Write-Host "Built, scanned and smoke-tested $image"

    $release = Get-Content -Raw -ErrorAction Stop (Join-Path $root "build\model\release.json") | ConvertFrom-Json
    if (-not $release.drift_reference_sha256) {
        Write-Host "warning: no drift reference in this export: fireguard-drift:$tag not built (keep drift.enabled false for it)"
    }
    else {
        $driftImage = "fireguard-drift:$tag"
        docker build --target drift --build-arg "MODEL_VERSION=$version" -t $driftImage .
        if ($LASTEXITCODE) { throw "docker build (drift) failed" }
        Invoke-Trivy @("image", "--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--ignore-unfixed",
            "--exit-code", "1", "--ignorefile", ".trivyignore.yaml", $driftImage)
        # Like the CronJob: read-only, no capabilities; the reference must match release.json.
        docker run --rm --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges $driftImage `
            python -c "import evidently; from pathlib import Path; from serving.drift import load_reference; r, ref = load_reference(Path('/opt/model')); print('reference v' + str(r['version']), len(ref), 'rows')"
        if ($LASTEXITCODE) { throw "drift image self-check failed" }
        Write-Host "Built, scanned and checked $driftImage"
    }
}
catch {
    Write-Host "build_image FAILED: $_"
    foreach ($built in $image, $driftImage) { if ($built) { docker rmi -f $built | Out-Null } }
    exit 1
}
finally {
    Pop-Location -ErrorAction SilentlyContinue
}
