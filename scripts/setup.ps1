# One-command setup of the REAPER toolkit on a new PC (e.g. a fresh clone at home).
#
#   git clone --recurse-submodules https://github.com/FrogJuice/reaper-toolkit.git
#   cd reaper-toolkit
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#
# Everything is per-user; nothing is installed system-wide. If a prerequisite is missing (Python 3.12, Visual Studio
# Build Tools with C++, REAPER) the script stops and says what to install. Safe to run again (it updates in place).
#
# What it does:
#   1. checks prerequisites                     5. builds + installs TK Master / TK Flag (per-user VST3 folder)
#   2. fetches JUCE + REAPER SDK (submodules)   6. installs the CONTRIB JSFX and the REAPER scripts (bridge, names)
#   3. creates glue\.venv with exact packages   7. writes %APPDATA%\ReaperToolkit\config.json (profiles, library)
#   4. regenerates the test audio               8. writes .mcp.json for this folder (the reaper-glue server)
param(
  [string]$ProfilesDir = "",    # default: the repo's profiles\ folder (in git)
  [string]$LibraryDir = "",     # default: <OneDrive>\ReaperToolkit\library (analysis cache, only needed to rebuild profiles)
  [switch]$SkipTests,           # skip the quick test run at the end
  [switch]$SkipBuild            # skip building/installing the plugins (e.g. while REAPER is open)
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
function Step($t) { Write-Host "`n== $t" -ForegroundColor Cyan }
function Fail($t) { Write-Host "`nSTOPPED: $t" -ForegroundColor Red; exit 1 }

# ---------------------------------------------------------------- 1. prerequisites
Step "Checking prerequisites"
$missing = @()
$py = $null
try { $v = & py -3.12 -c "import sys; print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0) { $py = $v.Trim() } } catch {}
if (-not $py) { $missing += "Python 3.12 (https://www.python.org/downloads/ - 'Install for me only' is fine; not the Microsoft Store one)" }
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = if (Test-Path $vswhere) { & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath } else { $null }
if (-not $vs) { $missing += "Visual Studio 2022 Build Tools with 'Desktop development with C++' (https://visualstudio.microsoft.com/downloads/ > Tools for Visual Studio)" }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { $missing += "Git for Windows (https://git-scm.com/download/win)" }
$reaperRes = "$env:APPDATA\REAPER"
if (-not (Test-Path $reaperRes)) { $missing += "REAPER (install it and open it once so it creates $reaperRes)" }
if ($missing) { Fail ("install these first, then run this script again:`n  - " + ($missing -join "`n  - ")) }
Write-Host "Python: $py"; Write-Host "Build tools: $vs"; Write-Host "REAPER resources: $reaperRes"

# ---------------------------------------------------------------- 2. submodules
Step "Fetching JUCE and the REAPER SDK"
Push-Location $root
git submodule update --init --recursive
if ($LASTEXITCODE) { Pop-Location; Fail "git submodule update failed" }
Pop-Location

# ---------------------------------------------------------------- 3. Python environment
Step "Python environment (glue\.venv)"
$venv = "$root\glue\.venv"
$vpy = "$venv\Scripts\python.exe"
if (-not (Test-Path $vpy)) { & $py -m venv $venv; if ($LASTEXITCODE) { Fail "could not create $venv" } }
& $vpy -m pip install --upgrade pip --quiet
# Exact versions from the working PC. --no-deps because basic-pitch 0.4.0's own pins exclude Python 3.12 (its ONNX
# model runs fine with the locked packages); the lock file already lists every dependency.
& $vpy -m pip install --no-deps -r "$root\glue\requirements-lock.txt" --quiet
if ($LASTEXITCODE) { Fail "pip install failed (see above)" }
& $vpy -m pip check | Out-Null   # informational; basic-pitch's pins always "conflict"

# ---------------------------------------------------------------- 4. test audio
Step "Generating test audio (shared\test_vectors\generated, not stored in git)"
& $vpy "$root\shared\test_vectors\generate.py" | Out-Null
if ($LASTEXITCODE) { Fail "test vector generation failed" }

# ---------------------------------------------------------------- 5. plugins
Step "Building and installing TK Master and TK Flag (takes a few minutes the first time)"
if ($SkipBuild) { Write-Host "skipped (-SkipBuild)" }
else {
  if (Get-Process reaper -ErrorAction SilentlyContinue) { Fail "close REAPER first (it locks the plugin files), or run with -SkipBuild" }
  & "$PSScriptRoot\build-plugins.ps1"
  if ($LASTEXITCODE) { Fail "plugin build failed" }
  Write-Host "Installed to $env:LOCALAPPDATA\Programs\Common\VST3"
}

# ---------------------------------------------------------------- 6. REAPER scripts and JSFX
Step "Installing the CONTRIB JSFX and REAPER scripts"
& "$PSScriptRoot\install-jsfx.ps1"
$sc = "$reaperRes\Scripts\ReaperToolkit"
New-Item -ItemType Directory -Force $sc | Out-Null
Copy-Item "$root\glue\bridge\tk_bridge.lua" $sc -Force
New-Item -ItemType Directory -Force "$env:USERPROFILE\.reaper-toolkit\bridge" | Out-Null
Write-Host "Bridge script: $sc\tk_bridge.lua (load it once in REAPER: Actions > New action > Load ReaScript)"

# ---------------------------------------------------------------- 7. config
Step "Toolkit config"
if (-not $ProfilesDir) { $ProfilesDir = Join-Path $root "profiles" }
if (-not $LibraryDir) {
  $od = if ($env:OneDrive) { $env:OneDrive } else { "$env:USERPROFILE\OneDrive" }
  $LibraryDir = Join-Path $od "ReaperToolkit\library"
}
if (-not (Test-Path $LibraryDir)) {
  Write-Host "Note: $LibraryDir doesn't exist (yet). It's only needed to rebuild profiles from your liked songs;" -ForegroundColor Yellow
  Write-Host "      sign in to the same OneDrive and let it sync, or run again with -LibraryDir <folder>." -ForegroundColor Yellow
}
$cfgDir = "$env:APPDATA\ReaperToolkit"
New-Item -ItemType Directory -Force $cfgDir | Out-Null
$cfgFile = "$cfgDir\config.json"
$cfg = if (Test-Path $cfgFile) { Get-Content $cfgFile -Raw | ConvertFrom-Json } else { [pscustomobject]@{ format = "tk.config"; version = 1 } }
$cfg | Add-Member -NotePropertyName profiles_dir -NotePropertyValue ($ProfilesDir -replace '\\', '/') -Force
$cfg | Add-Member -NotePropertyName library_dir -NotePropertyValue ($LibraryDir -replace '\\', '/') -Force
[System.IO.File]::WriteAllText($cfgFile, ($cfg | ConvertTo-Json), (New-Object System.Text.UTF8Encoding $false))
Write-Host "Config: $cfgFile -> profiles in $ProfilesDir, library in $LibraryDir"

# ---------------------------------------------------------------- 8. Claude MCP config for this folder
Step "Claude connection (.mcp.json, not stored in git: it holds this PC's paths)"
$g = ("$root\glue" -replace '\\', '/')
$mcp = @"
{
  "mcpServers": {
    "reaper-glue": {
      "type": "stdio",
      "command": "$g/.venv/Scripts/python.exe",
      "args": ["-m", "tk_glue.mcp_server"],
      "env": { "PYTHONPATH": "$g", "PYTHONIOENCODING": "utf-8" }
    }
  }
}
"@
[System.IO.File]::WriteAllText("$root\.mcp.json", $mcp, (New-Object System.Text.UTF8Encoding $false))
Write-Host "Wrote $root\.mcp.json (open this folder in Claude Code and approve 'reaper-glue')"

# ---------------------------------------------------------------- test run (takes a few minutes)
if (-not $SkipTests) {
  Step "Test run (analysis core, profiles, bridge folder; a few minutes)"
  Push-Location "$root\glue"
  & $vpy -m pytest -q -p no:cacheprovider tests\test_analysis_core.py tests\test_profiles.py tests\test_bridge_dir.py
  $t = $LASTEXITCODE
  Pop-Location
  if ($t) { Write-Host "Some tests failed (above). The install is done; tell Claude what failed." -ForegroundColor Yellow }
}
Write-Host "`nDone. Next: open REAPER, load and run tk_bridge.lua, add TK Master / TK Flag. See README.md." -ForegroundColor Green
