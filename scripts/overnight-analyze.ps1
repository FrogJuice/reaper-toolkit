# Unattended Spotify-loopback analysis of the approved picks (scheduled by Task Scheduler).
# Refuses to start if Spotify normalization/EQ/crossfade look on, or if not logged in. Resumable: rerun any night.
param([string]$Until = "10:00")
$root = Split-Path -Parent $PSScriptRoot
$cfg = Get-Content "$env:APPDATA\ReaperToolkit\config.json" -Raw | ConvertFrom-Json
$lib = Join-Path (Split-Path -Parent $cfg.profiles_dir) "library"
$logDir = Join-Path $lib "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("analyze-" + (Get-Date -Format "yyyyMMdd-HHmm") + ".log")
$env:PYTHONUNBUFFERED = "1"
Push-Location "$root\glue"
"=== start $(Get-Date -Format s)" | Out-File -Encoding utf8 $log
& .\.venv\Scripts\python.exe -m tk_glue.profiles analyze --playback --yes --until $Until *>> $log
"=== exit $LASTEXITCODE at $(Get-Date -Format s)" | Out-File -Append -Encoding utf8 $log
& .\.venv\Scripts\python.exe -m tk_glue.profiles build *>> $log
Pop-Location
