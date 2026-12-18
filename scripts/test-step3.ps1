# Step 3 (MASTER v1): build + install, all pytest suites (Steps 1-3), pluginval strictness 10 on a hidden
# desktop, and the REAPER demo render on a hidden desktop. Nothing appears on screen. Exit 0 = all pass.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
& "$PSScriptRoot\build-plugins.ps1" | Out-Null
if ($LASTEXITCODE) { Write-Host "FAIL: build"; exit 1 }
Push-Location "$root\glue"
.\.venv\Scripts\python.exe -m pytest -q --no-header -p no:cacheprovider
$py = $LASTEXITCODE
Pop-Location
& "$PSScriptRoot\run-pluginval.ps1" -Strictness 10 | Select-Object -Last 2
$pv = $LASTEXITCODE
& "$PSScriptRoot\test-step3-demo.ps1" | Select-Object -Last 25
$demo = $LASTEXITCODE
Write-Host "pytest=$py pluginval=$pv demo=$demo"
if ($py -or $pv -or $demo) { exit 1 } else { exit 0 }
