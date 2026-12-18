# Step 3 demo: TK Master inside an isolated REAPER on a hidden desktop (nothing shows on screen).
# Learn -> Apply -> Refine -> render, plus A/B bypass and level-matched renders, then compare with the
# offline tool. Needs build/step3 fixtures (run the Step 3 pytest first). Exit 0 = pass.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$s3 = "$root\build\step3"
$demo = "$s3\demo"
if (-not (Test-Path "$s3\mix_48k.wav")) { Write-Host "missing fixtures: run glue tests/test_master.py first"; exit 2 }
Remove-Item -Recurse -Force $demo -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $demo | Out-Null
# Test profiles folder (build/step3) via TK_CONFIG; inherited by the hidden REAPER and the plugin.
$cfgJson = '{"format":"tk.config","version":1,"profiles_dir":"' + ($s3.Replace([char]92, [char]47)) + '"}'
[IO.File]::WriteAllText("$s3\tk_config.json", $cfgJson, (New-Object Text.UTF8Encoding $false))
$env:TK_CONFIG = "$s3\tk_config.json"
$lua = (Get-Content "$root\plugins\master\test\demo_render.lua" -Raw).Replace("__OUT__", $demo).Replace("__MIX__", "$s3\mix_48k.wav")
[IO.File]::WriteAllText("$demo\demo_render.lua", $lua, (New-Object Text.UTF8Encoding $false))
$rc = & "$PSScriptRoot\lib\Invoke-HiddenReaper.ps1" -Script "$demo\demo_render.lua" -OutDir $demo -TimeoutSec 240
Remove-Item Env:TK_CONFIG
Write-Host "REAPER exit: $rc"
Get-Content "$demo\demo_result.txt" -ErrorAction SilentlyContinue
Get-Content "$demo\hidden-desktop.log" -ErrorAction SilentlyContinue | Select-String "DIALOG"
& "$root\glue\.venv\Scripts\python.exe" "$root\glue\tests\step3_demo_check.py" $s3
exit $LASTEXITCODE
