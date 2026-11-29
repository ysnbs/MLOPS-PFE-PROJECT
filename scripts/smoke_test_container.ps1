# Run the API image like production (read-only root fs, /tmp tmpfs, no capabilities) and
# check readiness, a real fire prediction, the served model checksum and the upload limits.
#   .\scripts\smoke_test_container.ps1 -Image fireguard-api:dev
param(
    [Parameter(Mandatory = $true)][string]$Image,
    [int]$Port = 8000,
    [int]$ReadyTimeoutSeconds = 120
)
# Not "Stop": PowerShell 5.1 would turn native stderr (docker/trivy progress) into errors when
# output is redirected. Every native call checks $LASTEXITCODE; cmdlets use -ErrorAction Stop.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root "venv\Scripts\python.exe"
$api = "http://127.0.0.1:$Port"
$name = "fireguard-smoke-$PID"
$scratch = Join-Path ([IO.Path]::GetTempPath()) $name
New-Item -ItemType Directory -Force -ErrorAction Stop $scratch | Out-Null
$responseFile = Join-Path $scratch "response.json"

# Returns @{ Status = <int>; Body = <string> } (curl.exe: PowerShell 5.1 has no multipart -Form).
function Send-Request([string]$Path, [string[]]$CurlArgs = @()) {
    $status = & curl.exe -s -o $responseFile -w "%{http_code}" @CurlArgs "$api$Path"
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

Push-Location $root  # python -c below imports src/
try {
    docker run -d --name $name --read-only --tmpfs /tmp --cap-drop ALL `
        --security-opt no-new-privileges -p "${Port}:8000" $Image | Out-Null
    if ($LASTEXITCODE) { throw "docker run failed" }

    # The model loads before the server listens, so the first answer of /ready is final.
    $deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
    do {
        Start-Sleep -Seconds 2
        $ready = Send-Request "/ready"
    } while ($ready.Status -eq 0 -and (Get-Date) -lt $deadline)
    Assert-Status $ready 200 "GET /ready"
    Assert-Status (Send-Request "/health") 200 "GET /health"

    $metadata = Send-Request "/metadata"
    Assert-Status $metadata 200 "GET /metadata"
    $served = ($metadata.Body | ConvertFrom-Json).sha256
    $built = (Get-Content -Raw -ErrorAction Stop (Join-Path $root "build\model\release.json") | ConvertFrom-Json).sha256
    if ($served -ne $built) { throw "served sha256 $served != build/model/release.json $built" }
    Write-Host "ok   /metadata sha256 matches build/model/release.json ($served)"

    # A frozen test-set image that has a fire box.
    $fireImage = & $python -c @"
from src.config import load_config
from src.data_checks import labelled_images
config = load_config()
fire = next(i for i, n in config['data']['class_names'].items() if n == 'fire')
print(labelled_images(config['data']['dir'], 'test', 1, class_id=fire)[0])
"@
    if ($LASTEXITCODE) { throw "could not pick a fire test image" }
    $times = @()
    foreach ($i in 1..5) {
        $start = Get-Date
        $prediction = Send-Request "/predict" @("-F", "file=@$fireImage")
        $times += ((Get-Date) - $start).TotalMilliseconds
        Assert-Status $prediction 200 "POST /predict $(Split-Path -Leaf $fireImage) (#$i)"
    }
    $result = $prediction.Body | ConvertFrom-Json
    $fields = "detections", "alert", "threshold", "image_width", "image_height", "inference_ms", "model_version"
    $missing = $fields | Where-Object { $result.PSObject.Properties.Name -notcontains $_ }
    if ($missing) { throw "/predict response lacks $($missing -join ', ')" }
    $wall = ($times | Measure-Object -Average -Minimum -Maximum)
    Write-Host ("     detections={0} alert={1} inference_ms={2} round-trip ms avg={3:N0} min={4:N0} max={5:N0}" -f `
        $result.detections.Count, $result.alert, $result.inference_ms, $wall.Average, $wall.Minimum, $wall.Maximum)

    $big = Join-Path $scratch "big.jpg"
    $bytes = New-Object byte[] (11MB)
    (New-Object System.Random).NextBytes($bytes)
    [IO.File]::WriteAllBytes($big, $bytes)
    Assert-Status (Send-Request "/predict" @("-F", "file=@$big")) 413 "POST /predict 11 MB"

    $text = Join-Path $scratch "notes.txt"
    Set-Content -Path $text -Value "not an image" -Encoding ascii
    Assert-Status (Send-Request "/predict" @("-F", "file=@$text")) 415 "POST /predict .txt"
    Write-Host "Smoke test passed: $Image"
}
catch {
    Write-Host "Smoke test FAILED: $_"
    docker logs --tail 40 $name 2>&1 | ForEach-Object { Write-Host $_ }
    exit 1
}
finally {
    docker rm -f $name | Out-Null
    Pop-Location
    Remove-Item -Recurse -Force $scratch -ErrorAction SilentlyContinue
}
