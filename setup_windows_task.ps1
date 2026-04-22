# SORI Windows 작업 스케줄러 등록 스크립트
#
# 이 스크립트는 SORI 봇이
#   ① 매일 아침 06:50
#   ② 사용자 로그온 시(부팅 후)
# 자동으로 실행되도록 등록합니다.
#
# 사용법:
#   1. PowerShell을 관리자 권한으로 연다
#   2. cd C:\Users\k1203\OneDrive\Desktop\sori
#   3. .\setup_windows_task.ps1

$TaskNameDaily = "SORI_Daily"
$TaskNameLogon = "SORI_Logon"
$ScriptPath = "C:\Users\k1203\OneDrive\Desktop\sori\start_sori.vbs"
$RunCommand = "wscript.exe `"$ScriptPath`""

# 1. 매일 06:50 등록 (이미 있으면 덮어쓰기)
schtasks /Create `
    /TN $TaskNameDaily `
    /TR "$RunCommand" `
    /SC DAILY `
    /ST 06:50 `
    /F `
    /RL HIGHEST `
    /NP 2>$null

# 2. 로그온 시 등록 (이미 있으면 덮어쓰기)
schtasks /Create `
    /TN $TaskNameLogon `
    /TR "$RunCommand" `
    /SC ONLOGON `
    /F `
    /RL HIGHEST `
    /NP 2>$null

Write-Host ""
Write-Host "========================================" -ForegroundColor Green
Write-Host "  ✅ SORI 작업 스케줄러 등록 완료" -ForegroundColor Green
Write-Host "========================================" -ForegroundColor Green
Write-Host ""
Write-Host "작업 ① : $TaskNameDaily"
Write-Host "  - 매일 오전 06:50 실행"
Write-Host ""
Write-Host "작업 ② : $TaskNameLogon"
Write-Host "  - 사용자 로그온 시(부팅 후) 실행"
Write-Host ""
Write-Host "실행 파일 : $ScriptPath"
Write-Host ""
Write-Host "삭제하려면:"
Write-Host "  schtasks /Delete /TN $TaskNameDaily /F"
Write-Host "  schtasks /Delete /TN $TaskNameLogon /F"
Write-Host ""
Write-Host "확인하려면:"
Write-Host "  schtasks /Query /TN $TaskNameDaily"
Write-Host "  schtasks /Query /TN $TaskNameLogon"
Write-Host ""
