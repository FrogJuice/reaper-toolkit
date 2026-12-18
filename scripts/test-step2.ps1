# Step 2: profile builder tests.
#   Offline (default): library/families/picks, cache + rebuild determinism, coverage flags, capture logic
#   on a virtual clock, RAM-only guard, resume, local files, one-off profiles. Also reruns Step 1 tests.
#   -Hardware: also plays a test vector at -60 dB (inaudible) on the default output and checks the real
#   WASAPI loopback capture path against file analysis (writes build/step2_hw_report.json).
param([switch]$Hardware)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
& "$PSScriptRoot\build-plugins.ps1" -NoInstall | Out-Null
if ($LASTEXITCODE) { Write-Host "FAIL: build"; exit 1 }
Push-Location "$root\glue"
.\.venv\Scripts\python.exe -m pytest -q --no-header -p no:cacheprovider
$rc = $LASTEXITCODE
if ($Hardware) {
    .\.venv\Scripts\python.exe tests\hw_loopback_agreement.py
    if ($LASTEXITCODE) { $rc = 1 }
}
Pop-Location
exit $rc
