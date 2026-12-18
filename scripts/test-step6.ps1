# Step 6 (FLAG MIDI): build, planted-error MIDI fixtures, TK Flag on three MIDI tracks inside an isolated REAPER on a
# hidden desktop (GLUE's clash analysis is run from REAPER via ExecProcess), then the checker.
# Optional: -Pluginval (strictness 10). Exit 0 = pass.
param([switch]$Pluginval, [switch]$NoBuild)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$py = "$root\glue\.venv\Scripts\python.exe"
$s6 = "$root\build\step6"
$fix = "$s6\fixtures"
$out = "$s6\run"
if (-not $NoBuild) { & "$PSScriptRoot\build-plugins.ps1" | Out-Null; if ($LASTEXITCODE) { Write-Host "FAIL: build"; exit 1 } }
& $py "$root\glue\tests\step6_fixtures.py" $fix
$pv = 0
if ($Pluginval) {
  & "$PSScriptRoot\run-pluginval.ps1" -Plugin "$root\build\plugins-release\flag\TkFlag_artefacts\Release\VST3\TK Flag.vst3" -Strictness 10 | Select-Object -Last 2
  $pv = $LASTEXITCODE
}
Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$out\status" | Out-Null
$fwd = { param($p) $p.Replace([char]92, [char]47) }
$lua = (Get-Content "$root\plugins\flag\test\flag_midi_test.lua" -Raw).Replace("__OUT__", (& $fwd $out)).Replace("__FIX__", (& $fwd $fix)).Replace("__PY__", (& $fwd $py))
[IO.File]::WriteAllText("$out\flag_midi_test.lua", $lua, (New-Object Text.UTF8Encoding $false))
[IO.File]::WriteAllText("$out\miditest.rpp", "<REAPER_PROJECT 0.1 `"7.84/win64`" 0`r`n>`r`n", (New-Object Text.UTF8Encoding $false))
$env:TK_FLAG_STATUS_DIR = "$out\status"   # test-only status files
$env:PYTHONPATH = "$root\glue"            # lets REAPER's ExecProcess run "python -m tk_glue.midi_analysis"
$rc = & "$PSScriptRoot\lib\Invoke-HiddenReaper.ps1" -Script "$out\flag_midi_test.lua" -OutDir $out -TimeoutSec 240 -CaptureDir $out -Project "$out\miditest.rpp"
Remove-Item Env:TK_FLAG_STATUS_DIR, Env:PYTHONPATH
Write-Host "REAPER exit: $rc"
Get-Content "$out\hidden-desktop.log" -ErrorAction SilentlyContinue | Select-String "DIALOG" | Where-Object { $_ -notmatch "About REAPER" }
& $py "$root\glue\tests\step6_check.py" $s6
$chk = $LASTEXITCODE
if ($Pluginval) { Write-Host "pluginval exit: $pv" }
if ($chk -or $pv) { exit 1 } else { exit 0 }
