# Validate a built VST3 with pluginval (repo-local copy in third_party/tools) on a hidden desktop, so any
# editor windows the GUI tests open never appear on your screen. Prints pluginval's log; exit 0 = pass.
param(
  [string]$Plugin = "",
  [int]$Strictness = 10,
  [int]$TimeoutSec = 900
)
$root = Split-Path -Parent $PSScriptRoot
if (-not $Plugin) { $Plugin = "$root\build\plugins-release\master\TkMaster_artefacts\Release\VST3\TK Master.vst3" }
$pv = "$root\third_party\tools\pluginval-1.0.4\pluginval.exe"
if (-not (Test-Path $pv)) { Write-Host "pluginval not found at $pv"; exit 2 }
$out = "$root\build\pluginval"
New-Item -ItemType Directory -Force $out | Out-Null
if (-not ("TkHiddenDesktop" -as [type])) { Add-Type -Path "$PSScriptRoot\lib\HiddenDesktop.cs" }
$log = "$out\pluginval-$((Split-Path $Plugin -Leaf) -replace ' ','_').txt"
Remove-Item $log -ErrorAction SilentlyContinue
$args = "--validate `"$Plugin`" --strictness-level $Strictness --validate-in-process --output-dir `"$out`" --timeout-ms 600000"
$rc = [TkHiddenDesktop]::Run($pv, $args, $out, $TimeoutSec * 1000, "$out\hidden-desktop.log")
$latest = Get-ChildItem $out -Filter "*.txt" | Where-Object { $_.Name -notlike "pluginval-*" } | Sort-Object LastWriteTime | Select-Object -Last 1
if ($latest) { Copy-Item $latest.FullName $log -Force; Get-Content $log }
Write-Host "pluginval exit code: $rc (strictness $Strictness)"
exit $rc
