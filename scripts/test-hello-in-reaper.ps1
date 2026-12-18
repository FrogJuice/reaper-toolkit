# Step 0 test: load TK Hello in an isolated REAPER on a HIDDEN desktop and run the REAPER-API probe.
# Nothing shows on your screen; dialogs are auto-dismissed and logged. Your running REAPER and your
# REAPER config are never touched. Exit code 0 = PASS.
param([int]$TimeoutSec = 90)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $env:TEMP ("tk_hello_test_" + (Get-Date -Format yyyyMMdd_HHmmss))
New-Item -ItemType Directory -Force $out | Out-Null

python -c "import wave,struct,math,sys; w=wave.open(sys.argv[1],'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000); w.writeframes(b''.join(struct.pack('<h',int(8000*math.sin(2*math.pi*220*i/48000))) for i in range(48000*3))); w.close()" "$out\tone.wav"

# TK Hello isn't installed permanently: copy the built bundle in for this test and remove it afterwards.
$helloSrc = "$root\build\plugins-release\hello\TkHello_artefacts\Release\VST3\TK Hello.vst3"
$helloDst = "$env:LOCALAPPDATA\Programs\Common\VST3\TK Hello.vst3"
if (-not (Test-Path $helloSrc)) { Write-Host "FAIL: build TK Hello first (scripts\build-plugins.ps1)"; exit 1 }
$helloTemp = -not (Test-Path $helloDst)
if ($helloTemp) { Copy-Item $helloSrc $helloDst -Recurse }

$env:TK_TEST_DIR = $out.Replace('\','/')
$env:TK_PROBE_OUT = "$out\probe_result.json"
try { $rc = & "$PSScriptRoot\lib\Invoke-HiddenReaper.ps1" -Script "$root\plugins\hello\test\probe_driver.lua" -OutDir $out -TimeoutSec $TimeoutSec }
finally { if ($helloTemp) { Remove-Item $helloDst -Recurse -Force -ErrorAction SilentlyContinue } }
$dialogs = @(Get-Content "$out\hidden-desktop.log" | Select-String 'DIALOG')
Write-Host "REAPER exit: $rc; dialogs auto-dismissed: $($dialogs.Count)"
$dialogs | ForEach-Object { Write-Host "  $($_.Line)" }

if (-not (Test-Path "$out\driver_result.txt")) { Write-Host "FAIL: driver produced no result ($out)"; exit 1 }
$r = @{}; foreach ($l in Get-Content "$out\driver_result.txt") { if ($l -match '^([a-z_0-9]+)=(.*)$') { $r[$matches[1]] = $matches[2] } }
$probe = Get-Content "$out\probe_result.json" -Raw | ConvertFrom-Json
$checks = [ordered]@{
  'plugin loaded in REAPER'                 = [int]$r.fx_index -ge 0
  'IReaperHostApplication available'        = $probe.ireaper_host_application
  'probe ran on REAPER main/GUI thread'     = $probe.probe_on_message_thread -and $probe.same_thread_as_reaper_main_window
  'stretch markers created (0 -> 2)'        = $probe.stretch_markers_after -eq 2
  'take pitch edited (+0.37 st)'            = [math]::Abs($probe.pitch_after - 0.37) -lt 1e-9
  'edits are ONE undo step'                 = $r.undo_is_single_probe_step -eq 'true'
  'undo restores markers and pitch'         = $r.markers_after_undo -eq '0' -and [double]$r.pitch_after_undo -eq 0
}
$fail = 0
foreach ($k in $checks.Keys) { $ok = [bool]$checks[$k]; if (-not $ok) { $fail++ }; "{0}  {1}" -f ($(if ($ok) {'PASS'} else {'FAIL'})), $k }
Write-Host "Artifacts: $out"
exit $fail
