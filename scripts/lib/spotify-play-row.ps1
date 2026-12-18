# Presses the Play button of one song row in the Spotify desktop app via Windows UI Automation (accessibility API).
# Spotify names those buttons "Play <title> by <artists>". Used by glue/tk_glue/profiles/smtc_player.py after opening the
# song's spotify:track: link (which navigates to it but doesn't reliably start it). Prints the pressed button's name,
# or "notfound". Changes nothing but what Spotify plays.
param([Parameter(Mandatory)] [string]$Title, [int]$TimeoutMs = 8000)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$want = "Play $Title by ".ToLowerInvariant()
$wantLoose = "Play $Title".ToLowerInvariant()
$cond = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)
$sw = [Diagnostics.Stopwatch]::StartNew()
while ($sw.ElapsedMilliseconds -lt $TimeoutMs) {
  $p = Get-Process Spotify -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if ($p) {
    $root = $A::FromHandle($p.MainWindowHandle)
    $hit = $null
    foreach ($b in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)) {
      $n = $b.Current.Name.ToLowerInvariant()
      if ($n.StartsWith($want)) { $hit = $b; break }
      if (-not $hit -and ($n -eq $wantLoose -or $n.StartsWith($wantLoose + " ("))) { $hit = $b }
    }
    if ($hit) {
      $hit.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
      Write-Output $hit.Current.Name
      exit 0
    }
  }
  Start-Sleep -Milliseconds 400
}
Write-Output "notfound"
exit 1
