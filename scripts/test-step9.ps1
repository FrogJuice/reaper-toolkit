# Step 9 (integration): FLAG shows GLUE's flags, FLAG's nudge buttons (native edits, preview first, one undo step),
# TK Master requests a GLUE full-mix analysis. Hidden REAPER + bridge; driver glue/tests/step9_drive.py.
# Run scripts/build-plugins.ps1 first (or pass -Build). Exit 0 = all checks pass.
param([int]$TimeoutSec = 900, [switch]$Build)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$py = "$root\glue\.venv\Scripts\python.exe"
$s9 = "$root\build\step9"
$fix = "$s9\fixtures"
$out = "$s9\run"
if ($Build) { & "$PSScriptRoot\build-plugins.ps1" | Out-Null; if ($LASTEXITCODE) { Write-Host "FAIL: build"; exit 1 } }
& $py "$root\glue\tests\step7_fixtures.py" $fix | Out-Null   # same material as Step 7
Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$out\bridge", "$out\status" | Out-Null
$fwd = { param($p) $p.Replace([char]92, [char]47) }
$lua = (Get-Content "$root\glue\tests\reaper\step9_setup.lua" -Raw).Replace("__FIX__", (& $fwd $fix)).Replace("__BRIDGE__", (& $fwd "$root\glue\bridge\tk_bridge.lua")).Replace("__OUT__", (& $fwd $out))
[IO.File]::WriteAllText("$out\step9_setup.lua", $lua, (New-Object Text.UTF8Encoding $false))
[IO.File]::WriteAllText("$out\step9test.rpp", "<REAPER_PROJECT 0.1 `"7.84/win64`" 0`r`n>`r`n", (New-Object Text.UTF8Encoding $false))
$env:TK_BRIDGE_DIR = "$out\bridge"
$env:TK_BRIDGE_QUIT_REAPER = "1"
$env:TK_FLAG_STATUS_DIR = "$out\status"
$job = Start-Job -ScriptBlock {
  param($runner, $script, $outDir, $proj, $t)
  & $runner -Script $script -OutDir $outDir -TimeoutSec $t -Project $proj -CaptureDir $outDir
} -ArgumentList "$PSScriptRoot\lib\Invoke-HiddenReaper.ps1", "$out\step9_setup.lua", $out, "$out\step9test.rpp", $TimeoutSec
& $py "$root\glue\tests\step9_drive.py" $s9
$chk = $LASTEXITCODE
if (-not (Wait-Job $job -Timeout 60)) {
  Get-CimInstance Win32_Process -Filter "Name='reaper.exe'" | Where-Object { $_.CommandLine -like "*step9test.rpp*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host "stopped test REAPER $($_.ProcessId)" }
}
$rc = Receive-Job $job -Wait -AutoRemoveJob
Remove-Item Env:TK_BRIDGE_DIR, Env:TK_BRIDGE_QUIT_REAPER, Env:TK_FLAG_STATUS_DIR
Write-Host "REAPER exit: $rc"
Get-Content "$out\setup_log.txt" -ErrorAction SilentlyContinue
Get-Content "$out\hidden-desktop.log" -ErrorAction SilentlyContinue | Select-String "DIALOG" | Where-Object { $_ -notmatch "About REAPER" }
exit $chk
