# Isolated REAPER resource folder for automated tests (build\reaper-test-cfg).
# Your real REAPER config is only read (scan cache is copied), never written.
function Initialize-ReaperTestConfig {
  param([string]$Root, [int]$AudioMode = -1)
  $cfg = Join-Path $Root "build\reaper-test-cfg"
  New-Item -ItemType Directory -Force $cfg | Out-Null
  $ini = "$cfg\reaper.ini"
  if (-not (Test-Path $ini)) {
    @"
[REAPER]
vstpath64=$env:LOCALAPPDATA\Programs\Common\VST3
loadlastproj=0
splashscreen=0
"@ | Set-Content -Encoding ASCII $ini
  }
  if ($AudioMode -lt 0) { $AudioMode = $script:TkDummyAudioMode }
  if ($AudioMode -ge 0) {
    # Replace/insert [audioconfig] mode so the test instance never grabs your audio interface.
    $text = Get-Content $ini -Raw
    $text = [regex]::Replace($text, '(?ms)^\[audioconfig\].*?(?=^\[|\z)', '')
    $text = $text.TrimEnd() + "`r`n[audioconfig]`r`nmode=$AudioMode`r`n"
    Set-Content -Encoding ASCII $ini $text
  }
  foreach ($f in 'reaper-vstplugins64.ini','reaper-vstshells64.ini') {
    if (-not (Test-Path "$cfg\$f") -and (Test-Path "$env:APPDATA\REAPER\$f")) { Copy-Item "$env:APPDATA\REAPER\$f" "$cfg\$f" }
  }
  return $cfg
}
$script:TkDummyAudioMode = 4    # verified 2026-11-19 on REAPER 7.84: mode 4 = "Dummy Audio"
