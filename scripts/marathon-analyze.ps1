# Long unattended Spotify playback analysis (Spotify app via Windows media controls; audio analysed in RAM only,
# never saved). Approved picks first, then extended picks interleaved by family; builds family profiles at the end.
# Stop early: create <library>\STOP (checked between songs). Log: <library>\logs\marathon-*.log
param([double]$Hours = 28)
$root = Split-Path -Parent $PSScriptRoot
$cfg = Get-Content "$env:APPDATA\ReaperToolkit\config.json" -Raw | ConvertFrom-Json
$lib = Join-Path (Split-Path -Parent $cfg.profiles_dir) "library"
$logDir = Join-Path $lib "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
Remove-Item (Join-Path $lib "STOP") -ErrorAction SilentlyContinue
$log = Join-Path $logDir ("marathon-" + (Get-Date -Format "yyyyMMdd-HHmm") + ".log")
$env:PYTHONUNBUFFERED = "1"
Push-Location "$root\glue"
"=== start $(Get-Date -Format s), $Hours h" | Out-File -Encoding utf8 $log
$env:PYTHONIOENCODING = "utf-8"
& .\.venv\Scripts\python.exe -m tk_glue.profiles marathon --hours $Hours --extended 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log
"=== exit $LASTEXITCODE at $(Get-Date -Format s)" | Out-File -Append -Encoding utf8 $log
Pop-Location
