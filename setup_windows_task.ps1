# SORI 자동 시작과 바탕화면 수동 시작 아이콘을 한 번에 구성한다.
$ErrorActionPreference = "Stop"

$SoriRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$StartScript = Join-Path $SoriRoot "start_sori.vbs"
$TaskName = "SORI_AutoStart"
$CurrentUser = "$env:USERDOMAIN\$env:USERNAME"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).
    IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Start-Process -FilePath "powershell.exe" `
        -Verb RunAs `
        -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit 0
}

$action = New-ScheduledTaskAction `
    -Execute "wscript.exe" `
    -Argument "`"$StartScript`"" `
    -WorkingDirectory $SoriRoot
$triggers = @(
    (New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser),
    (New-ScheduledTaskTrigger -Daily -At "06:50")
)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 72) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal `
    -UserId $CurrentUser `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Trigger $triggers `
    -Action $action `
    -Principal $principal `
    -Settings $settings `
    -Force | Out-Null

$desktopDir = [Environment]::GetFolderPath("Desktop")
$startShortcutPath = Join-Path $desktopDir "SORI_start.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($startShortcutPath)
$shortcut.TargetPath = "$env:SystemRoot\System32\wscript.exe"
$shortcut.Arguments = "`"$StartScript`" --replace"
$shortcut.WorkingDirectory = $SoriRoot
$shortcut.IconLocation = "$env:SystemRoot\System32\shell32.dll,238"
$shortcut.Description = "SORI 수동 시작: 기존 SORI를 확인 후 새로 시작"
$shortcut.WindowStyle = 7
$shortcut.Save()

$registered = Get-ScheduledTask -TaskName $TaskName
if (-not $registered) {
    throw "$TaskName 등록 확인 실패"
}
Write-Host "SORI 자동 시작과 바탕화면 시작 아이콘 구성이 완료되었습니다."
