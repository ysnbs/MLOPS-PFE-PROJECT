<#
.SYNOPSIS
  Start the local MLflow tracking server + model registry on http://127.0.0.1:5000.

  Runs and the registry are stored in C:\mlops\mlflow\mlflow.db; artifacts
  (weights, plots) in C:\mlops\mlflow\artifacts, served through the server
  so clients never need direct file access. Keep this window open while
  training or while the CI pipeline runs.
#>
param(
    [string]$MlopsHome = $(if ($env:MLOPS_HOME) { $env:MLOPS_HOME } else { "C:\mlops" }),
    [int]$Port = 5000
)
$ErrorActionPreference = "Stop"

$store = Join-Path $MlopsHome "mlflow"
New-Item -ItemType Directory -Force (Join-Path $store "artifacts") | Out-Null
$db = "sqlite:///" + ((Join-Path $store "mlflow.db") -replace "\\", "/")
$mlflow = Join-Path $MlopsHome "venv\Scripts\mlflow.exe"
if (-not (Test-Path $mlflow)) { $mlflow = "mlflow" }

& $mlflow server `
    --backend-store-uri $db `
    --artifacts-destination (Join-Path $store "artifacts") `
    --host 127.0.0.1 `
    --port $Port
