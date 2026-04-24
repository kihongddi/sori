$names = @("SORI_Logon", "SORI_Daily")
foreach ($n in $names) {
    $t = Get-ScheduledTask -TaskName $n
    $t.Settings.DisallowStartIfOnBatteries = $false
    $t.Settings.StopIfGoingOnBatteries = $false
    $t | Set-ScheduledTask
}
$l = Get-ScheduledTask -TaskName "SORI_Logon"
$l.Triggers[0].Delay = "PT1M"
$l | Set-ScheduledTask
Write-Host "Done. Tasks fixed."
