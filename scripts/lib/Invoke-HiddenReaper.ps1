# Start an isolated REAPER instance on a hidden desktop and run one Lua script in it.
# Nothing appears on the user's screen. Dialogs are auto-dismissed and logged to
# <OutDir>\hidden-desktop.log. Only the process started here is ever stopped.
# Returns REAPER's exit code (-1 = stopped on timeout).
param(
  [Parameter(Mandatory)] [string]$Script,
  [Parameter(Mandatory)] [string]$OutDir,
  [int]$TimeoutSec = 90,
  [string]$Project = "",  # optional .rpp to open; otherwise a new empty project
  [string]$CaptureDir = "" # optional: save PNGs of open plugin windows (capture_NN.png) here
)
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not ("TkHiddenDesktop" -as [type])) { Add-Type -Path "$PSScriptRoot\HiddenDesktop.cs" }
. "$PSScriptRoot\ReaperTestConfig.ps1"
$cfg = Initialize-ReaperTestConfig -Root $root
$exe = "$env:ProgramFiles\REAPER (x64)\reaper.exe"
$projArg = if ($Project) { "`"$Project`"" } else { "-new" }
$args = "-newinst -nosplash -cfgfile `"$cfg\reaper.ini`" $projArg `"$Script`""
if ($CaptureDir) {
  if (-not ("TkWindowCapture" -as [type])) { Add-Type -Path "$PSScriptRoot\WindowCapture.cs" -ReferencedAssemblies System.Drawing }
  [TkWindowCapture]::Dir = $CaptureDir
  [TkHiddenDesktop]::PluginWindowHook = [Action[IntPtr, string]] { param($h, $t) [TkWindowCapture]::Hook($h, $t) }
} else { [TkHiddenDesktop]::PluginWindowHook = $null }
[TkHiddenDesktop]::Run($exe, $args, $OutDir, $TimeoutSec * 1000, "$OutDir\hidden-desktop.log")
