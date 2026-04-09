# scheduler.py
# 뉴스를 자동으로 주기적으로 수집하는 스케줄러
#
# 하루 타임라인 (설계 문서 F파트 기준):
#   08:00        → 아침 브리핑 (DART + RSS 전체 수집)
#   09:00~15:30  → 2분마다 DART 공시 체크 (새 공시 있으면 즉시 알림)
#   15:30        → 마감 안내 메시지
#
# python-telegram-bot의 JobQueue를 써요.
# JobQueue = "몇 분마다 이 함수 실행해줘" 를 처리해주는 기능

from datetime import datetime
from telegram.ext import ContextTypes
from news.dart import get_recent_disclosures
from news.rss import get_rss_news
from news.collector import run_morning_briefing, _send_rss_briefing
from telegram_bot.sender import send_message

# 이미 보낸 항목 저장 (중복 알림 방지)
# 봇이 켜져있는 동안만 유지되는 임시 메모리예요
_sent_dart_ids = set()   # DART 공시 접수번호
_sent_rss_hashes = set() # RSS 기사 해시(제목 지문)


async def job_morning_briefing(context: ContextTypes.DEFAULT_TYPE):
    """
    아침 브리핑 자동 실행 함수예요.
    매일 08:00에 자동으로 실행됩니다.
    """
    print(f"⏰ 아침 브리핑 자동 실행 ({datetime.now().strftime('%H:%M')})")
    run_morning_briefing()


async def job_dart_check(context: ContextTypes.DEFAULT_TYPE):
    """
    DART 공시 주기적 체크 함수예요.
    장 중(09:00~15:30)에 2분마다 자동으로 실행됩니다.
    새로운 공시가 있으면 텔레그램으로 즉시 알림.
    """
    now = datetime.now()
    hour = now.hour
    minute = now.minute

    # 장 중 시간(09:00~15:30)에만 실행
    if not _is_market_hours(hour, minute):
        return

    # DART 공시 가져오기 (오늘치)
    disclosures = get_recent_disclosures(days=1)

    for item in disclosures:
        # 접수번호로 이미 보낸 공시인지 확인
        dart_id = item.get("raw", {}).get("rcept_no", "")

        if dart_id and dart_id not in _sent_dart_ids:
            # 중요도 60점 이상인 것만 알림
            if item.get("importance", 0) >= 60:
                msg = (
                    f"⚡ <b>공시 알림</b>\n\n"
                    f"🏢 <b>{item.get('company', '')}</b>\n"
                    f"📄 {item.get('title', '')}\n"
                    f"📅 {item.get('date', '')}\n"
                    f"🔗 {item.get('url', '')}"
                )
                send_message(msg)

            # 보낸 것으로 기록 (점수 낮아도 기록해서 중복 방지)
            _sent_dart_ids.add(dart_id)


async def job_rss_check(context: ContextTypes.DEFAULT_TYPE):
    """매일 07:00 — 신문처럼 카테고리별 뉴스 브리핑"""
    articles = get_rss_news(max_articles=30)

    new_articles = []
    for item in articles:
        h = item.get("hash", "")
        if h and h not in _sent_rss_hashes:
            new_articles.append(item)
            _sent_rss_hashes.add(h)

    if not new_articles:
        return

    _send_rss_briefing(new_articles)


async def job_market_close(context: ContextTypes.DEFAULT_TYPE):
    """
    장 마감 안내 함수예요.
    매일 15:30에 자동으로 실행됩니다.
    """
    send_message(
        "🌙 <b>장 마감 (15:30) + 시간외 종료 (18:00)</b>\n\n"
        "오늘 하루 수고하셨어요!"
    )


def _is_market_hours(hour: int, minute: int) -> bool:
    """
    지금이 장 중 시간(09:00~15:30)인지 확인하는 함수예요.
    """
    if hour == 9 and minute >= 0:
        return True
    if 10 <= hour <= 14:
        return True
    if hour == 15 and minute <= 30:
        return True
    return False


def setup_jobs(application):
    """
    봇 시작할 때 모든 자동 실행 작업을 등록하는 함수예요.
    bot.py에서 이 함수를 호출합니다.

    등록되는 작업들:
    - 아침 브리핑: 매일 08:00
    - DART 체크: 2분마다 (장 중에만 실제 동작)
    - 장 마감 안내: 매일 15:30
    """
    job_queue = application.job_queue

    # ── 아침 브리핑: 매일 08:00 ─────────────
    # time(8, 0) = 오전 8시 0분
    from datetime import time
    import pytz

    kst = pytz.timezone("Asia/Seoul")   # 한국 시간대

    # ── 아침 브리핑: DART 연동 후 재활성화 예정 ──
    # DART 비활성화 중 + RSS는 07:00에 이미 전송 → 중복 방지로 비활성화
    # job_queue.run_daily(job_morning_briefing, time=time(7, 30, tzinfo=kst), name="아침브리핑")

    # ── DART 공시 체크: 비활성화 ────────────
    # 포지션 종목 연동(토스증권) 완료 후 재활성화 예정
    # job_queue.run_repeating(job_dart_check, interval=120, first=10, name="DART체크")

    # ── RSS 뉴스 체크: 매일 07:00 ──────────────
    job_queue.run_daily(
        job_rss_check,
        time=time(7, 0, tzinfo=kst),
        name="RSS체크"
    )

    # ── 장 마감 안내: 매일 15:30 ────────────
    job_queue.run_daily(
        job_market_close,
        time=time(20, 0, tzinfo=kst),   # 매일 오후 8시 (한국 시간)
        name="장마감"
    )

    print("✅ 자동 스케줄 등록 완료!")
    print("   - 아침 브리핑: 비활성화 (DART 연동 후 재개)")
    print("   - DART 공시 체크: 비활성화 (토스 연동 후 재개)")
    print("   - RSS 뉴스 체크: 매일 07:00")
    print("   - 장 마감 안내: 매일 20:00")
