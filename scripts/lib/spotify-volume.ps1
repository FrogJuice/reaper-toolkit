# Reads (never sets) the Spotify desktop app's volume slider through Windows UI Automation. Prints 0..1, or "unknown".
# Used before playback analysis: Spotify's prefs file (app.player.volume) is only written with a delay.
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$p = Get-Process Spotify -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $p) { "unknown"; exit 1 }
$cond = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Slider)
$s = $null
foreach ($x in $A::FromHandle($p.MainWindowHandle).FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)) {
  if ($x.Current.Name -eq "Change volume") { $s = $x; break }
}
if (-not $s) { "unknown"; exit 1 }
$rv = $null
if (-not $s.TryGetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern, [ref]$rv)) { "unknown"; exit 1 }
$c = $rv.Current
[string]::Format([Globalization.CultureInfo]::InvariantCulture, "{0}", ($c.Value - $c.Minimum) / ($c.Maximum - $c.Minimum))
