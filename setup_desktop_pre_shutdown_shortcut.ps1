# 바탕화면에 SORI "종료전 정리" 바로가기(.lnk) 생성 — 한 번만 실행
$SoriRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$Desk = [Environment]::GetFolderPath('Desktop')
# 일부 환경에서 한글 .lnk 저장이 실패해 영문 파일명 사용
$LnkPath = Join-Path $Desk 'SORI_pre_shutdown.lnk'

$pyCmd = Get-Command py -ErrorAction SilentlyContinue
if (-not $pyCmd) { throw "py 를 PATH에서 찾을 수 없습니다. Python 설치를 확인하세요." }
$pyPath = $pyCmd.Source

$Wsh = New-Object -ComObject WScript.Shell
$Sc = $Wsh.CreateShortcut($LnkPath)
$Sc.TargetPath = $pyPath
$Sc.Arguments = "-3 `"$SoriRoot\pre_shutdown.py`""
$Sc.WorkingDirectory = $SoriRoot
$Sc.IconLocation = "$env:SystemRoot\System32\shell32.dll,238"
$Sc.Description = 'SORI: 종료 안내 Telegram 전송 후 main.py 프로세스 종료'
$Sc.WindowStyle = 7
$Sc.Save()

Write-Host "OK:" $LnkPath
