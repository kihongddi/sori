# main.py
# 소리(SORI) 봇 실행 진입점
# 이 파일을 실행하면 모든 게 시작됩니다: py main.py
#
# 실행 모드:
#   py main.py         → 봇 정상 실행
#   py main.py --test  → 핵심 모듈 안전 점검 (봇 안 켜짐)

import os
import sys
import logging
import re
import subprocess
from logging.handlers import RotatingFileHandler
from pathlib import Path

import config
from config import check_config, TELEGRAM_BOT_TOKEN
from telegram_bot.bot import run_bot
from telegram_bot.sender import send_message

_SORI_ROOT = Path(__file__).resolve().parent
_PID_FILE = _SORI_ROOT / ".sori.pid"
_SENSITIVE_LOG_PATTERN = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_SENSITIVE_CONFIG_NAMES = (
    "TELEGRAM_BOT_TOKEN",
    "OPENROUTER_API_KEY",
    "GROQ_API_KEY",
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


def _find_sori_process_ids() -> list[int]:
    """현재 프로젝트의 main.py로 실행된 다른 Python 프로세스만 찾는다."""
    if os.name != "nt":
        return []
    claimed_pid = 0
    pid_file_mtime = 0.0
    try:
        claimed_pid = int(_PID_FILE.read_text(encoding="utf-8").strip())
        pid_file_mtime = _PID_FILE.stat().st_mtime
    except (OSError, ValueError):
        pass
    root_ps = str(_SORI_ROOT).replace("'", "''")
    command = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); "
        f"$root = '{root_ps}'; $claimedPid = {claimed_pid}; "
        "Get-CimInstance Win32_Process "
        "| Where-Object { $_.Name -in @('python.exe','pythonw.exe') -and "
        "$_.CommandLine -and $_.CommandLine -like '*main.py*' -and "
        "($_.CommandLine.Contains($root) -or $_.ProcessId -eq $claimedPid) } "
        "| ForEach-Object { "
        "$isRoot = $_.CommandLine.Contains($root); "
        "$started = ([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds(); "
        "Write-Output \"$($_.ProcessId)|$isRoot|$started\" }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        logging.getLogger("sori.main").warning("SORI 프로세스 조회 실패: %s", exc)
        return []
    if result.returncode != 0:
        logging.getLogger("sori.main").warning(
            "SORI 프로세스 조회 실패(code=%s)", result.returncode
        )
        return []
    current_pid = os.getpid()
    pids: list[int] = []
    for line in result.stdout.splitlines():
        try:
            raw_pid, raw_root_match, raw_started = line.strip().split("|", 2)
            pid = int(raw_pid)
            root_match = raw_root_match.lower() == "true"
            started_at = float(raw_started)
        except (TypeError, ValueError):
            continue
        # 전체 경로가 없는 과거 실행은 PID 파일이 프로세스 시작 직후 만들어진
        # 경우에만 인정한다. 오래된 PID가 다른 프로그램에 재사용된 경우는 건너뛴다.
        if not root_match and (
            pid != claimed_pid
            or pid_file_mtime <= 0
            or abs(pid_file_mtime - started_at) > 120
        ):
            continue
        if pid != current_pid and pid not in pids:
            pids.append(pid)
    return pids


def _prepare_single_instance(*, replace: bool) -> bool:
    """자동 시작은 기존 봇을 유지하고, 수동 시작만 검증된 기존 봇을 교체한다."""
    existing = _find_sori_process_ids()
    if existing and not replace:
        _safe_print(f"🟢 SORI가 이미 실행 중입니다 (PID {existing[0]}).")
        return False

    for pid in existing:
        result = subprocess.run(
            ["taskkill", "/F", "/PID", str(pid)],
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            logging.getLogger("sori.main").error(
                "기존 SORI 종료 실패(PID %s, code=%s)", pid, result.returncode
            )
            return False
        _safe_print(f"🔴 기존 SORI 프로세스(PID {pid}) 종료")

    try:
        _PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError as exc:
        logging.getLogger("sori.main").error("PID 파일 저장 실패: %s", exc)
        return False
    return True


def _clear_own_pid_file() -> None:
    """정상 종료할 때 현재 프로세스가 만든 PID 파일만 지운다."""
    try:
        if _PID_FILE.exists() and _PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            _PID_FILE.unlink()
    except OSError as exc:
        logging.getLogger("sori.main").warning("PID 파일 정리 실패: %s", exc)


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

    # main()이 같은 프로세스에서 다시 불려도 같은 로그가 두 번 찍히지 않게 한다.
    if any(getattr(handler, "_sori_handler", False) for handler in root.handlers):
        return
    root.addFilter(secret_filter)

    # 콘솔 출력
    ch = logging.StreamHandler(sys.stdout)
    ch._sori_handler = True
    ch.setFormatter(fmt)
    ch.addFilter(secret_filter)
    root.addHandler(ch)

    # 파일 출력 (5MB × 3개 보관) — 서버 환경에서 실패해도 콘솔 로그로 계속 실행
    try:
        fh = RotatingFileHandler(
            _SORI_ROOT / "sori.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        fh._sori_handler = True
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
        run_core_test()
        return

    _safe_print("=" * 40)
    _safe_print(f"  소리(SORI) - 주식 추천·복기 알림봇")
    _safe_print("=" * 40)

    # ── 1. 설정값 확인 ──────────────────────
    try:
        check_config()
    except ValueError as e:
        _safe_print(str(e))
        _safe_print("\n💡 .env 파일을 열어서 값을 입력해주세요!")
        return

    # 자동 시작은 이미 실행 중인 봇을 유지하고, 바탕화면 수동 시작만 교체한다.
    if not _prepare_single_instance(replace="--replace" in sys.argv):
        return

    # ── 2. 시작 알림 전송 ───────────────────
    try:
        send_message("🟢 소리 시작")
    except Exception as e:
        _safe_print(f"⚠️ 시작 알림 전송 실패: {e}")

    # ── 2.5 부팅 시 놓친 스케줄 catch-up ───
    try:
        from boot_catchup import run_catchup
        run_catchup()
    except Exception as e:
        logger = logging.getLogger("sori.main")
        logger.warning("Boot catch-up 오류 (무시): %s", e)

    # ── 3. 봇 실행 ──────────────────────────
    try:
        run_bot(token=TELEGRAM_BOT_TOKEN)
    finally:
        _clear_own_pid_file()


def run_core_test():
    """
    외부 API와 운영 봇을 실행하지 않는 핵심 import 점검.

    실행: py main.py --test
    """
    _safe_print("\n🧪 SORI 핵심 점검 모드")
    _safe_print("-" * 40)

    from scheduler.jobs import setup_jobs  # noqa: F401
    from stock.screener import screen_stocks  # noqa: F401
    import stock.v3_engine  # noqa: F401
    import stock.trade_review  # noqa: F401
    from telegram_bot.sender import send_message_ok  # noqa: F401

    _safe_print("\n✅ 테스트 완료!")


if __name__ == "__main__":
    main()
