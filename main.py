# main.py
# 소리(SORI) 봇 실행 진입점
# 이 파일을 실행하면 모든 게 시작됩니다: py main.py
#
# 실행 모드:
#   py main.py         → 봇 정상 실행
#   py main.py --test  → 뉴스 수집 테스트만 실행 (봇 안 켜짐)

import sys
import logging
import threading
from logging.handlers import RotatingFileHandler
from config import check_config
from telegram_bot.bot import run_bot
from telegram_bot.sender import send_message


def _setup_logging():
    """
    콘솔 + 파일 동시 로깅 설정.
    sori.log → 5MB 초과 시 자동 교체, 최대 3개 파일 보관.
    """
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # 콘솔 출력
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    root.addHandler(ch)

    # 파일 출력 (5MB × 3개 보관) — 서버 환경에서 실패해도 콘솔 로그로 계속 실행
    try:
        fh = RotatingFileHandler("sori.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass


def main():
    _setup_logging()

    print("=" * 40)
    print("  소리(SORI) - 주식 자동매매 알림봇")
    print("=" * 40)

    # ── 1. 설정값 확인 ──────────────────────
    try:
        check_config()
    except ValueError as e:
        print(e)
        print("\n💡 .env 파일을 열어서 값을 입력해주세요!")
        return

    # ── 테스트 모드 ─────────────────────────
    # py main.py --test 로 실행하면 뉴스 수집만 테스트하고 종료
    if "--test" in sys.argv:
        run_news_test()
        return

    # ── 2. 시작 알림 전송 ───────────────────
    try:
        send_message("🟢")
    except Exception as e:
        print(f"⚠️ 시작 알림 전송 실패: {e}")

    # ── 3. 텔레그램 채널 리더 실행 (별도 스레드) ──
    # 봇과 채널 리더가 동시에 돌아야 해서 스레드로 분리해요
    # 스레드 = 두 가지 일을 동시에 처리하는 방법
    from news.channel_reader import run_channel_reader
    channel_thread = threading.Thread(target=run_channel_reader, daemon=True)
    channel_thread.start()

    # ── 4. 봇 실행 ──────────────────────────
    try:
        run_bot()
    finally:
        send_message("🔴")


def run_news_test():
    """
    뉴스 수집 테스트 함수예요.
    DART API 키 발급 후 이걸로 먼저 테스트해보세요.

    실행: py main.py --test
    """
    print("\n🧪 뉴스 수집 테스트 모드")
    print("-" * 40)

    from news.collector import run_morning_briefing
    run_morning_briefing()

    print("\n✅ 테스트 완료! 텔레그램을 확인해보세요.")


if __name__ == "__main__":
    main()
