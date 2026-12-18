# Step 1: build the C++ analysis core + CLI, (re)generate shared vectors if missing, run all tests.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
& "$PSScriptRoot\build-plugins.ps1" -NoInstall | Out-Null
if ($LASTEXITCODE) { Write-Host "FAIL: build"; exit 1 }
Push-Location "$root\glue"
.\.venv\Scripts\python.exe -m pytest -q --no-header -p no:cacheprovider
$rc = $LASTEXITCODE
Pop-Location
Write-Host "Measured diffs: $root\build\step1_report.json"
exit $rc
