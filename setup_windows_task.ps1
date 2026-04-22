# SORI Windows Task Scheduler Setup
#
# Usage: Run PowerShell as Administrator
#   cd C:\Users\k1203\OneDrive\Desktop\sori
#   .\setup_windows_task.ps1

$ErrorActionPreference = "Stop"

$TaskNameDaily = "SORI_Daily"
$TaskNameLogon = "SORI_Logon"
$ScriptPath = "C:\Users\k1203\OneDrive\Desktop\sori\start_sori.vbs"
$CurrentUser = "$env:USERDOMAIN\$env:USERNAME"
$LogonTaskRegistered = $false
$StartupShortcutCreated = $false

# Elevate automatically when not running as administrator.
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).
    IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "관리자 권한이 필요합니다. UAC 승인 창이 뜨면 '예'를 눌러주세요." -ForegroundColor Yellow
    Start-Process -FilePath "powershell.exe" `
        -Verb RunAs `
        -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit 0
}

# Settings: run on battery, don't stop on battery, max 72h runtime
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 72) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

# 1. Daily at 06:50
$TriggerDaily = New-ScheduledTaskTrigger -Daily -At "06:50"
$Action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument `"$ScriptPath`"
$Principal = New-ScheduledTaskPrincipal -UserId $CurrentUser -LogonType Interactive -RunLevel Limited
try {
    Register-ScheduledTask -TaskName $TaskNameDaily `
        -Trigger $TriggerDaily `
        -Action $Action `
        -Principal $Principal `
        -Settings $Settings `
        -Force | Out-Null
} catch {
    Write-Host "Failed to register $TaskNameDaily : $($_.Exception.Message)" -ForegroundColor Red
    throw
}

# 2. At logon (1 min delay)
$TriggerLogon = New-ScheduledTaskTrigger -AtLogon -RandomDelay (New-TimeSpan -Minutes 1)
try {
    Register-ScheduledTask -TaskName $TaskNameLogon `
        -Trigger $TriggerLogon `
        -Action $Action `
        -Principal $Principal `
        -Settings $Settings `
        -Force | Out-Null
    $LogonTaskRegistered = $true
} catch {
    Write-Host "Failed to register $TaskNameLogon : $($_.Exception.Message)" -ForegroundColor Yellow
    Write-Host "Trying Startup-folder fallback..." -ForegroundColor Yellow

    $startupDir = [Environment]::GetFolderPath("Startup")
    $shortcutPath = Join-Path $startupDir "SORI.lnk"
    $wshell = New-Object -ComObject WScript.Shell
    $shortcut = $wshell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = "wscript.exe"
    $shortcut.Arguments = "`"$ScriptPath`""
    $shortcut.WorkingDirectory = "C:\Users\k1203\OneDrive\Desktop\sori"
    $shortcut.WindowStyle = 7
    $shortcut.Save()
    $StartupShortcutCreated = $true
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Green
Write-Host "  SORI Task Scheduler Registered" -ForegroundColor Green
Write-Host "========================================" -ForegroundColor Green
Write-Host ""
Write-Host "Task 1: $TaskNameDaily (Daily 06:50)"
if ($LogonTaskRegistered) {
    Write-Host "Task 2: $TaskNameLogon (At logon + 1min delay)"
} else {
    Write-Host "Task 2: not created (permission denied)"
    if ($StartupShortcutCreated) {
        Write-Host "Fallback: Startup shortcut created (SORI.lnk)"
    }
}
Write-Host "Task user: $CurrentUser"
Write-Host ""
Write-Host "Settings:"
Write-Host "  - Run on battery / stay alive on battery"
Write-Host "  - 1 min delay after logon"
Write-Host "  - Retry up to 3 times on failure"
Write-Host ""

# Final verification (throws if missing)
Get-ScheduledTask -TaskName $TaskNameDaily | Out-Null
if ($LogonTaskRegistered) {
    Get-ScheduledTask -TaskName $TaskNameLogon | Out-Null
}
