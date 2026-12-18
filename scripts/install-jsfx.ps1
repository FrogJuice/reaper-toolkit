# Copy the CONTRIB JSFX and the optional names script into your REAPER resource folder
# (%APPDATA%\REAPER\Effects\ReaperToolkit and \Scripts\ReaperToolkit). Per-user, nothing system-wide.
# Undo: delete those two ReaperToolkit folders. REAPER picks the JSFX up on the next FX browser refresh (F5).
$root = Split-Path -Parent $PSScriptRoot
$res = "$env:APPDATA\REAPER"
if (-not (Test-Path $res)) { Write-Host "REAPER resource folder not found: $res"; exit 1 }
$fx = "$res\Effects\ReaperToolkit"; $sc = "$res\Scripts\ReaperToolkit"
New-Item -ItemType Directory -Force $fx, $sc | Out-Null
Copy-Item "$root\jsfx\tk_contrib_send.jsfx", "$root\jsfx\tk_contrib_view.jsfx" $fx -Force
Copy-Item "$root\jsfx\tk_contrib_names.lua" $sc -Force
Write-Host "Installed JSFX to $fx"
Write-Host "Installed names script to $sc (add it once via Actions > Load ReaScript)"
