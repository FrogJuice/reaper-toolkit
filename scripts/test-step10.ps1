# Step 10 (GLUE MCP server): builds the Step 7 test project inside an isolated REAPER on a hidden desktop, starts the GLUE bridge
# in it; glue/tests/step10_drive.py talks to the MCP server over stdio like Claude would (analyse, worst flags, dry run, apply, undo, build profile).
# Exit 0 = all checks pass.
param([int]$TimeoutSec = 900)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$py = "$root\glue\.venv\Scripts\python.exe"
$s7 = "$root\build\step10"
$fix = "$s7\fixtures"
$out = "$s7\run"
& $py "$root\glue\tests\step7_fixtures.py" $fix | Out-Null
Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$out\bridge" | Out-Null
$fwd = { param($p) $p.Replace([char]92, [char]47) }
$lua = (Get-Content "$root\glue\tests\reaper\step7_setup.lua" -Raw).Replace("__FIX__", (& $fwd $fix)).Replace("__BRIDGE__", (& $fwd "$root\glue\bridge\tk_bridge.lua")).Replace("__OUT__", (& $fwd $out)).Replace("__RPPNAME__", "step10test.rpp")
[IO.File]::WriteAllText("$out\step7_setup.lua", $lua, (New-Object Text.UTF8Encoding $false))
[IO.File]::WriteAllText("$out\step10test.rpp", "<REAPER_PROJECT 0.1 `"7.84/win64`" 0`r`n>`r`n", (New-Object Text.UTF8Encoding $false))

$env:TK_BRIDGE_DIR = "$out\bridge"
$env:TK_BRIDGE_QUIT_REAPER = "1"     # the driver's "quit" also closes this test REAPER
$job = Start-Job -ScriptBlock {
  param($runner, $script, $outDir, $proj, $t)
  & $runner -Script $script -OutDir $outDir -TimeoutSec $t -Project $proj
} -ArgumentList "$PSScriptRoot\lib\Invoke-HiddenReaper.ps1", "$out\step7_setup.lua", $out, "$out\step10test.rpp", $TimeoutSec
& $py "$root\glue\tests\step10_drive.py" $s7
$chk = $LASTEXITCODE
# The driver always sends "quit". If the test REAPER is still up a minute later, stop it: only the instance that
# opened this test project (your own REAPER is never touched).
if (-not (Wait-Job $job -Timeout 60)) {
  Get-CimInstance Win32_Process -Filter "Name='reaper.exe'" | Where-Object { $_.CommandLine -like "*step10test.rpp*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host "stopped test REAPER $($_.ProcessId)" }
}
$rc = Receive-Job $job -Wait -AutoRemoveJob
Remove-Item Env:TK_BRIDGE_DIR, Env:TK_BRIDGE_QUIT_REAPER
Write-Host "REAPER exit: $rc"
Get-Content "$out\setup_log.txt" -ErrorAction SilentlyContinue
Get-Content "$out\hidden-desktop.log" -ErrorAction SilentlyContinue | Select-String "DIALOG" | Where-Object { $_ -notmatch "About REAPER" }
exit $chk
