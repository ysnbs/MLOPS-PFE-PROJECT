<#
.SYNOPSIS
  Prepare the local MLOps storage and Python environment (idempotent).

  C:\mlops\dvc-cache    shared DVC cache (dev checkout + CI runner hardlink to it)
  C:\mlops\dvc-remote   DVC remote (`dvc push` / `dvc pull`)
  C:\mlops\mlflow       MLflow backend store (SQLite) and artifacts
  C:\mlops\venv         pinned Python environment used by the CI runner

  Run from the repository root:  .\scripts\setup_mlops.ps1
#>
param(
    [string]$MlopsHome = $(if ($env:MLOPS_HOME) { $env:MLOPS_HOME } else { "C:\mlops" }),
    [string]$Python = "python",
    [switch]$SkipDvcPull
)
$ErrorActionPreference = "Stop"

foreach ($dir in "dvc-cache", "dvc-remote", "mlflow\artifacts") {
    New-Item -ItemType Directory -Force (Join-Path $MlopsHome $dir) | Out-Null
}

$venvPython = Join-Path $MlopsHome "venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating venv in $MlopsHome\venv"
    & $Python -m venv (Join-Path $MlopsHome "venv")
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
}

# requirements.lock pins every package; pip is a no-op when already satisfied.
& $venvPython -m pip install --disable-pip-version-check -q -r requirements.lock
if ($LASTEXITCODE) { exit $LASTEXITCODE }

if (-not $SkipDvcPull) {
    & (Join-Path $MlopsHome "venv\Scripts\dvc.exe") pull
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
}
Write-Host "MLOps environment ready in $MlopsHome"
