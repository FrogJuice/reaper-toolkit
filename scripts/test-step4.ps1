# Step 4 (CONTRIB): sine-vs-noise attribution and a 41-instance run in an isolated REAPER on a
# hidden desktop (nothing appears on screen), then the Python checker. Exit 0 = pass.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$py = "$root\glue\.venv\Scripts\python.exe"
$s4 = "$root\build\step4"
$out = "$s4\run"
$fix = "$s4\fixtures"
if (-not (Test-Path "$fix\noise_9.wav")) { & $py "$root\glue\tests\step4_fixtures.py" $fix }
Get-ChildItem -LiteralPath $out -File -ErrorAction SilentlyContinue | Remove-Item   # old dumps, renders, captures
New-Item -ItemType Directory -Force $out | Out-Null
# JSFX into the isolated test resource folder only (your REAPER is untouched).
$fxDir = "$root\build\reaper-test-cfg\Effects\ReaperToolkit"
New-Item -ItemType Directory -Force $fxDir | Out-Null
Copy-Item "$root\jsfx\tk_contrib_send.jsfx", "$root\jsfx\tk_contrib_view.jsfx" $fxDir -Force
$fwd = { param($p) $p.Replace([char]92, [char]47) }
$lua = (Get-Content "$root\jsfx\test\contrib_test.lua" -Raw).Replace("__OUT__", (& $fwd $out)).Replace("__FIX__", (& $fwd $fix)).Replace("__NAMES__", (& $fwd "$root\jsfx\tk_contrib_names.lua"))
[IO.File]::WriteAllText("$out\contrib_test.lua", $lua, (New-Object Text.UTF8Encoding $false))
$rc = & "$PSScriptRoot\lib\Invoke-HiddenReaper.ps1" -Script "$out\contrib_test.lua" -OutDir $out -TimeoutSec 240 -CaptureDir $out
Write-Host "REAPER exit: $rc"
Get-Content "$out\contrib_result.txt" -ErrorAction SilentlyContinue
Get-Content "$out\hidden-desktop.log" -ErrorAction SilentlyContinue | Select-String "DIALOG"
& $py "$root\glue\tests\step4_check.py" $s4
exit $LASTEXITCODE
