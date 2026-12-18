# Configure + build all JUCE plugins with VS 2022 Build Tools' bundled CMake/Ninja.
# Usage: .\scripts\build-plugins.ps1 [-Config Release|Debug] [-NoInstall]
param([string]$Config = "Release", [switch]$NoInstall)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw "MSVC build tools not found" }

# Import the x64 developer environment into this PowerShell process.
$env:PATH = "$(Split-Path $vswhere);$env:PATH"
$envDump = cmd /c "`"$vs\VC\Auxiliary\Build\vcvars64.bat`" >nul 2>&1 && set"
foreach ($line in $envDump) { if ($line -match '^([^=]+)=(.*)$') { Set-Item "env:$($matches[1])" $matches[2] } }

$cmakeBin = "$vs\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin"
$ninjaBin = "$vs\Common7\IDE\CommonExtensions\Microsoft\CMake\Ninja"
$env:PATH = "$cmakeBin;$ninjaBin;$env:PATH"

$build = Join-Path $root "build\plugins-$($Config.ToLower())"
$install = if ($NoInstall) { "OFF" } else { "ON" }
cmake -S "$root\plugins" -B $build -G Ninja "-DCMAKE_BUILD_TYPE=$Config" "-DTK_INSTALL_AFTER_BUILD=$install"
if ($LASTEXITCODE) { throw "configure failed" }
cmake --build $build --parallel
if ($LASTEXITCODE) { throw "build failed" }
