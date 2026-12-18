# Step 5 (FLAG audio): build, offline precision/recall with the CLI (same core), then TK Flag inside an isolated
# REAPER on a hidden desktop (nothing appears on screen): render pass per fixture, jump, GLUE sidecar, state,
# realtime pass + replay, 44.1 kHz. Then the checker. Optional: -Pluginval (strictness 10). Exit 0 = pass.
param([switch]$Pluginval, [switch]$NoBuild)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$py = "$root\glue\.venv\Scripts\python.exe"
$s5 = "$root\build\step5"
$fix = "$s5\fixtures"
$out = "$s5\run"
if (-not $NoBuild) { & "$PSScriptRoot\build-plugins.ps1" | Out-Null; if ($LASTEXITCODE) { Write-Host "FAIL: build"; exit 1 } }
if (-not (Test-Path "$fix\chords_s3.truth.json")) { & $py "$root\glue\tests\step5_fixtures.py" $fix | Out-Null }

Write-Host "== Offline CLI (same analysis core), all fixtures"
& $py "$root\glue\tests\step5_eval.py" cli $fix "$root\build\plugins-release\flag\tk_flag_cli.exe" "$s5\cli" | Select-Object -First 7

$pv = 0
if ($Pluginval) {
  & "$PSScriptRoot\run-pluginval.ps1" -Plugin "$root\build\plugins-release\flag\TkFlag_artefacts\Release\VST3\TK Flag.vst3" -Strictness 10 | Select-Object -Last 2
  $pv = $LASTEXITCODE
}

Write-Host "== TK Flag in REAPER (hidden desktop)"
Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $out | Out-Null
$cases = (Get-ChildItem "$fix\*.truth.json" | Sort-Object Name | ForEach-Object {
  $t = Get-Content $_.FullName -Raw | ConvertFrom-Json; "$($t.name):$($t.bpm)" }) -join ","
$fwd = { param($p) $p.Replace([char]92, [char]47) }
$lua = (Get-Content "$root\plugins\flag\test\flag_test.lua" -Raw).Replace("__OUT__", (& $fwd $out)).Replace("__FIX__", (& $fwd $fix)).Replace("__CASES__", $cases)
[IO.File]::WriteAllText("$out\flag_test.lua", $lua, (New-Object Text.UTF8Encoding $false))
# A saved (empty) project, so FLAG finds the project folder: exports and the GLUE sidecar live next to the .rpp.
[IO.File]::WriteAllText("$out\flagtest.rpp", "<REAPER_PROJECT 0.1 `"7.84/win64`" 0`r`n>`r`n", (New-Object Text.UTF8Encoding $false))
New-Item -ItemType Directory -Force "$out\status" | Out-Null
$env:TK_FLAG_STATUS_DIR = "$out\status"   # test-only status files (inherited by the hidden REAPER)
$rc = & "$PSScriptRoot\lib\Invoke-HiddenReaper.ps1" -Script "$out\flag_test.lua" -OutDir $out -TimeoutSec 420 -CaptureDir $out -Project "$out\flagtest.rpp"
Remove-Item Env:TK_FLAG_STATUS_DIR
Write-Host "REAPER exit: $rc"
Get-Content "$out\hidden-desktop.log" -ErrorAction SilentlyContinue | Select-String "DIALOG"
& $py "$root\glue\tests\step5_check.py" $s5
$chk = $LASTEXITCODE
if ($Pluginval) { Write-Host "pluginval exit: $pv" }
if ($chk -or $pv) { exit 1 } else { exit 0 }
