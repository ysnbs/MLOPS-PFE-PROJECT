# Regenerate the hash-pinned locks in requirements/ (Python 3.13).
#   serving.txt: the API container image, Linux x86_64 (CPU torch from the PyTorch index).
#   drift.txt:   the drift job image (Dockerfile target drift), Linux x86_64, no torch.
#   test.txt:    the unit-test CI job (no torch); universal, so it also installs on Windows.
# Run from anywhere: .\scripts\lock_deps.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$uv = Join-Path $root "venv\Scripts\uv.exe"

Push-Location $root
try {
    & $uv pip compile requirements/serving.in --python-version 3.13 `
        --python-platform x86_64-manylinux_2_28 --generate-hashes `
        --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match `
        --override requirements/serving-overrides.txt --emit-index-url -o requirements/serving.txt
    if ($LASTEXITCODE) { throw "serving lock failed" }
    & $uv pip compile requirements/drift.in --python-version 3.13 `
        --python-platform x86_64-manylinux_2_28 --generate-hashes -o requirements/drift.txt
    if ($LASTEXITCODE) { throw "drift lock failed" }
    & $uv pip compile requirements/test.in --python-version 3.13 --universal `
        --generate-hashes -o requirements/test.txt
    if ($LASTEXITCODE) { throw "test lock failed" }
}
finally {
    Pop-Location
}
