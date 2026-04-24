# pre_shutdown.py — 바탕화면 바로가기용: 종료 안내 텔레그램 전송 후 SORI(main.py) 정리
import os
import subprocess
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent


def _notify() -> bool:
    os.chdir(_ROOT)
    sys.path.insert(0, str(_ROOT))
    from telegram_bot.sender import deliver_shutdown_notice

    text = (
        "🔴 <b>종료 전 정리</b>\n"
        "바로가기를 눌렀습니다. 텔레그램 확인 후 PC를 끄셔도 됩니다.\n"
        "이어서 SORI(봇) 프로세스를 종료합니다."
    )
    return deliver_shutdown_notice(text)


def _stop_sori_processes():
    """이 폴더의 main.py 파이썬 프로세스만 — 우선 정상 종료, 실패 시 강제."""
    root = str(_ROOT.resolve())
    root_ps = root.replace("'", "''")
    ps = (
        f"$root = '{root_ps}'; "
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -and "
        "$_.CommandLine -like '*main.py*' -and "
        "$_.CommandLine.Contains($root) } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        cwd=str(_ROOT),
    )
    pids = []
    for line in (r.stdout or "").strip().splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    for pid in pids:
        if pid == os.getpid():
            continue
        subprocess.run(
            ["taskkill", "/PID", str(pid)],
            capture_output=True,
        )
    time.sleep(2)
    r2 = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
    )
    for line in (r2.stdout or "").strip().splitlines():
        line = line.strip()
        if line.isdigit():
            pid = int(line)
            if pid != os.getpid():
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid)],
                    capture_output=True,
                )


def main():
    try:
        ok = _notify()
        if not ok:
            print("텔레그램 전송이 완전히 실패했을 수 있습니다. 네트워크를 확인하세요.")
        _stop_sori_processes()
    except Exception as e:
        print("오류:", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
