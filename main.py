# main.py
# 소리(SORI) 봇 실행 진입점
# 이 파일을 실행하면 모든 게 시작됩니다: py main.py
#
# 실행 모드:
#   py main.py         → 봇 정상 실행
#   py main.py --test  → 뉴스 수집 테스트만 실행 (봇 안 켜짐)

import os
import sys
import logging
import re
import subprocess
import threading
import signal
import atexit
from logging.handlers import RotatingFileHandler
from pathlib import Path

import config
from config import check_config, TELEGRAM_BOT_TOKEN
from telegram_bot.bot import run_bot
from telegram_bot.sender import send_message, deliver_shutdown_notice

_PID_FILE = Path(".sori.pid")
_SORI_ROOT = Path(__file__).resolve().parent
_SENSITIVE_LOG_PATTERN = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_SENSITIVE_CONFIG_NAMES = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_API_HASH",
    "TELEGRAM_SESSION_STRING",
    "OPENROUTER_API_KEY",
    "GROQ_API_KEY",
    "DART_API_KEY",
    "KIWOOM_APP_KEY",
    "KIWOOM_SECRET_KEY",
    "TOSS_CLIENT_ID",
    "TOSS_CLIENT_SECRET",
    "TOSS_ACCOUNT_SEQ",
)


def _redact_sensitive_log_text(text: str) -> str:
    """로그에 토큰/키가 섞여 들어와도 저장 전에 가린다."""
    if not text:
        return text

    safe = str(text)
    for name in _SENSITIVE_CONFIG_NAMES:
        value = getattr(config, name, "") or ""
        if isinstance(value, str) and len(value) >= 8:
            safe = safe.replace(value, f"<{name}_REDACTED>")
    return _SENSITIVE_LOG_PATTERN.sub("bot<TELEGRAM_BOT_TOKEN_REDACTED>", safe)


class _SensitiveLogFilter(logging.Filter):
    """외부 라이브러리(httpx 등)가 URL 전체를 찍어도 시크릿을 남기지 않게 한다."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _redact_sensitive_log_text(record.getMessage())
        record.args = ()
        return True
_shutdown_notice_sent = False
# SetConsoleCtrlHandler 콜백은 GC 되면 안 됨 — 참조 유지
_WINDOWS_CTRL_HANDLER = None


def _shutdown_fallback_deliver(text: str):
    """
    인프로세스 전송 실패 시 짧은 자식 프로세스로 재시도(분리 실행).
    부모가 전원종료 등으로 즉사해도 자식이 더 오래 살아남을 때가 있다(보장은 아님).
    """
    try:
        import tempfile

        fd, tpath = tempfile.mkstemp(prefix="sori_sd_", suffix=".txt")
        os.write(fd, text.encode("utf-8"))
        os.close(fd)
        code = (
            "import os, sys;"
            "os.chdir(sys.argv[2]); sys.path.insert(0, sys.argv[2]);"
            "from pathlib import Path;"
            "from telegram_bot.sender import deliver_shutdown_notice;"
            "p=Path(sys.argv[1]);"
            "t=p.read_text(encoding='utf-8');"
            "deliver_shutdown_notice(t);"
            "p.unlink(missing_ok=True)"
        )
        cf = 0
        if os.name == "nt":
            cf = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200
            )
        subprocess.Popen(
            [sys.executable, "-c", code, tpath, str(_SORI_ROOT)],
            cwd=str(_SORI_ROOT),
            creationflags=cf,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        logging.getLogger("sori.main").warning("종료 알림 폴백 프로세스 실패: %s", e)


def _send_shutdown_notice(reason: str = ""):
    """종료 알림 — 강 재시도 + 실패 시 분리 프로세스 폴백. 1회만 본문 시도(전역 플래그)."""
    global _shutdown_notice_sent
    if _shutdown_notice_sent:
        return
    _shutdown_notice_sent = True
    suffix = f" ({reason})" if reason else ""
    text = f"🔴 서버가 종료되었습니다{suffix}"
    try:
        if deliver_shutdown_notice(text):
            return
        logging.getLogger("sori.main").error(
            "종료 알림: 인프로세스 deliver_shutdown_notice 실패 → 폴백 프로세스 실행"
        )
        _shutdown_fallback_deliver(text)
    except Exception as e:
        _safe_print(f"⚠️ 종료 알림 전송 실패: {e}")
        try:
            _shutdown_fallback_deliver(text)
        except Exception:
            pass


def _on_exit():
    _send_shutdown_notice("프로세스 종료")


def _on_signal(signum, frame):
    name = signal.Signals(signum).name if signum else str(signum)
    _send_shutdown_notice(f"신호 수신: {name}")


def _install_shutdown_hooks():
    atexit.register(_on_exit)
    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_signal)
        except Exception:
            pass

    prev_excepthook = sys.excepthook

    def _excepthook(exc_type, exc_value, exc_traceback):
        _send_shutdown_notice(f"치명적 예외: {exc_type.__name__}")
        prev_excepthook(exc_type, exc_value, exc_traceback)

    sys.excepthook = _excepthook


def _install_windows_console_shutdown():
    """
    Windows에서 전원(종료/재시작)·로그오프·콘솔 창 닫기(X)시 OS가
    atexit/정상 finally보다 먼저 콘솔 제어용 핸들러를 호출해 준다.
    atexit alone은 시스템 전원 끄기에선 대부분 실행되지 않는다.
    (작업 끝내기·감전 등으로 프로세스가 죽으면 이것도 불릴 수 없음)
    """
    global _WINDOWS_CTRL_HANDLER
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        # wincon.h — 콘솔 닫기(2) / 로그오프(5) / 시스템 종료(6)
        _CLOSE, _LOGOFF, _SHUTDOWN = 2, 5, 6

        kernel32 = ctypes.windll.kernel32

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
        def _handler(ctrl_type: int) -> wintypes.BOOL:
            if int(ctrl_type) in (_CLOSE, _LOGOFF, _SHUTDOWN):
                if int(ctrl_type) == _SHUTDOWN:
                    r = "Windows 시스템 전원 끄기(종료/재시작)"
                elif int(ctrl_type) == _LOGOFF:
                    r = "Windows 로그오프"
                else:
                    r = "콘솔 창 닫기"
                _send_shutdown_notice(r)
            # False = 기본/다음 핸들러로 넘겨 OS가 이어서 정리(프로세스 정상·강제 종료)
            return wintypes.BOOL(False)

        _WINDOWS_CTRL_HANDLER = _handler
        if not kernel32.SetConsoleCtrlHandler(_WINDOWS_CTRL_HANDLER, True):
            logging.getLogger("sori.main").warning("SetConsoleCtrlHandler 등록 실패")
    except Exception as e:
        logging.getLogger("sori.main").debug("SetConsoleCtrlHandler 생략: %s", e)


def _kill_previous_sori():
    """이전 SORI 프로세스가 있으면 종료 (중복 실행 방지)."""
    current_pid = os.getpid()
    killed = set()

    # 1) PID 파일 기반
    if _PID_FILE.exists():
        try:
            old_pid = int(_PID_FILE.read_text().strip())
            if old_pid != current_pid and old_pid not in killed:
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(old_pid)],
                    capture_output=True,
                    check=False,
                )
                killed.add(old_pid)
                _safe_print(f"🔴 이전 SORI 프로세스(PID {old_pid}) 종료")
        except (ValueError, OSError):
            pass

    # 2) 프로세스 목록 기반 — 동일 작업폴더에서 실행된 main.py만 정리
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-WmiObject Win32_Process -Filter \"Name='python.exe'\" "
                "| Where-Object { $_.CommandLine -like '*main.py*' -and $_.CommandLine -like '*OneDrive\\Desktop\\sori*' } "
                "| Select-Object -ExpandProperty ProcessId",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in result.stdout.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                pid = int(line)
                if pid != current_pid and pid not in killed:
                    subprocess.run(
                        ["taskkill", "/F", "/PID", str(pid)],
                        capture_output=True,
                        check=False,
                    )
                    killed.add(pid)
                    _safe_print(f"🔴 중복 SORI 프로세스(PID {pid}) 종료")
            except (ValueError, OSError):
                pass
    except Exception:
        pass

    _PID_FILE.write_text(str(current_pid))


def _configure_console_encoding():
    """
    Windows 콘솔 인코딩 문제를 줄이기 위해 UTF-8 출력으로 재설정.
    재설정 불가 환경에서는 기존 인코딩 유지.
    """
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _safe_print(text: str):
    """cp949 콘솔에서도 이모지 출력 시 예외를 방지."""
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe)


def _setup_logging():
    """
    콘솔 + 파일 동시 로깅 설정.
    sori.log → 5MB 초과 시 자동 교체, 최대 3개 파일 보관.
    """
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    secret_filter = _SensitiveLogFilter()

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addFilter(secret_filter)

    # 콘솔 출력
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    ch.addFilter(secret_filter)
    root.addHandler(ch)

    # 파일 출력 (5MB × 3개 보관) — 서버 환경에서 실패해도 콘솔 로그로 계속 실행
    try:
        fh = RotatingFileHandler("sori.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        fh.addFilter(secret_filter)
        root.addHandler(fh)
    except OSError:
        pass

    # httpx의 INFO 로그는 Telegram API URL 전체를 찍을 수 있어 운영 로그에서는 숨긴다.
    for logger_name in ("httpx", "httpcore", "urllib3", "telegram", "telegram.ext"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)


def main():
    _configure_console_encoding()
    _setup_logging()

    # 테스트 모드는 운영 봇을 건드리지 않는다.
    # 예전처럼 PID 정리보다 늦게 검사하면 `py main.py --test`가 실행 중인 봇을 종료할 수 있다.
    if "--test" in sys.argv:
        run_news_test()
        return

    _kill_previous_sori()
    _install_shutdown_hooks()
    _install_windows_console_shutdown()

    active_token = TELEGRAM_BOT_TOKEN
    bot_label = "소리"
    display_label = bot_label
    _safe_print("=" * 40)
    _safe_print(f"  소리(SORI) - 주식 자동매매 알림봇")
    _safe_print("=" * 40)

    # ── 1. 설정값 확인 ──────────────────────
    try:
        check_config()
    except ValueError as e:
        _safe_print(str(e))
        _safe_print("\n💡 .env 파일을 열어서 값을 입력해주세요!")
        return

    # ── 2. 시작 알림 전송 ───────────────────
    try:
        send_message(f"🟢 {bot_label} 시작")
    except Exception as e:
        _safe_print(f"⚠️ 시작 알림 전송 실패: {e}")

    # ── 2.5 부팅 시 놓친 스케줄 catch-up ───
    try:
        from boot_catchup import run_catchup
        run_catchup()
    except Exception as e:
        logger = logging.getLogger("sori.main")
        logger.warning("Boot catch-up 오류 (무시): %s", e)

    # ── 3. 텔레그램 채널 리더 (뉴스 수집 + catch-up)
    from news.channel_reader import run_channel_reader
    channel_thread = threading.Thread(target=run_channel_reader, daemon=True)
    channel_thread.start()

    # ── 4. 봇 실행 ──────────────────────────
    try:
        run_bot(token=active_token)
    finally:
        _send_shutdown_notice(f"{bot_label} 봇 종료")


def run_news_test():
    """
    뉴스 테스트 — 텔레그램 news_db 기반 브리핑.

    실행: py main.py --test
    """
    _safe_print("\n🧪 뉴스 테스트 모드")
    _safe_print("-" * 40)

    from news.news_db import get_today_news, get_news_count
    _safe_print(f"news_db 전체: {get_news_count()}건")
    today = get_today_news(20)
    _safe_print(f"오늘 뉴스: {len(today)}건")
    for n in today[:10]:
        _safe_print(f"  [{n.get('source','')}] {n['title'][:60]}")

    _safe_print("\n✅ 테스트 완료!")


if __name__ == "__main__":
    main()
