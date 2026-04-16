# scheduler.py
# 자동 스케줄 관리
#
# 타임라인:
#   07:00 — 새벽 속보 요약 (00:00~07:00 버퍼) + RSS 뉴스 브리핑
#   15:00 — 오버나이트 스윙 종목 추천 (핀업 테마 + 뉴스 분석)

from datetime import time
from telegram.ext import ContextTypes
from news.rss import get_rss_news
from news.collector import _send_rss_briefing
from news.summarizer import summarize_catchup
from telegram_bot.sender import send_message
import pytz

_sent_rss_hashes = set()
_KST = pytz.timezone("Asia/Seoul")


async def job_overnight_summary(context: ContextTypes.DEFAULT_TYPE):
    """매일 07:00 — 새벽(00:00~07:00) 동안 버퍼에 쌓인 속보 요약"""
    from news.channel_reader import flush_overnight_buffer
    items = flush_overnight_buffer()

    texts = [f"[{item['topic']}] {item['text']}" for item in items if item.get("text")]
    if not texts:
        return

    summary = summarize_catchup(texts)
    if summary:
        send_message(f"🌙 <b>[새벽 속보 요약 {len(texts)}건]</b>\n\n{summary}")


async def job_rss_check(context: ContextTypes.DEFAULT_TYPE):
    """매일 07:00 — RSS 뉴스 브리핑"""
    articles = get_rss_news(max_articles=30)

    new_articles = [a for a in articles if a.get("hash") and a["hash"] not in _sent_rss_hashes]
    for a in new_articles:
        _sent_rss_hashes.add(a["hash"])

    if new_articles:
        _send_rss_briefing(new_articles)


async def job_swing_recommendation(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 15:00 — 오버나이트 스윙 종목 추천.

    흐름:
      1. 핀업 → 오늘 상승 테마 목록 수집
      2. 테마 구성 종목 수집
      3. 거래대금/거래량/체결강도로 스크리닝
      4. 뉴스 DB에서 관련 뉴스 검색 (RAG)
      5. AI 분석 → 종목별 단기 매매 리포트
      6. 텔레그램 전송
    """
    import asyncio
    loop = asyncio.get_event_loop()

    send_message("⏳ <b>[15:00 오버나이트 추천]</b> 오늘 테마 분석 중...")

    try:
        # 1. 테마 + 구성 종목 수집
        from stock.theme_scanner import get_top_theme_stocks, get_rising_themes
        candidates = await loop.run_in_executor(
            None, lambda: get_top_theme_stocks(top_themes=5, min_theme_diff=3.0)
        )

        if not candidates:
            send_message("⚠️ 오늘 상승 테마가 없거나 데이터를 가져올 수 없어요.")
            return

        # 2. 스크리닝 (거래대금 50억 이상 + 복합점수 정렬)
        from stock.screener import screen_stocks
        screened = await loop.run_in_executor(
            None, lambda: screen_stocks(candidates, top_n=7)
        )

        if not screened:
            send_message("⚠️ 스크리닝 조건(거래대금 50억↑)을 통과한 종목이 없어요.")
            return

        # 3. 오늘 상승 테마 요약 헤더
        themes = await loop.run_in_executor(None, lambda: get_rising_themes(min_diff=3.0, limit=5))
        theme_summary = "\n".join(
            f"  #{t['rank']} {t['keyword']} <b>{t['diff']:+.1f}%</b>"
            for t in themes
        )
        header = (
            f"📊 <b>[오버나이트 추천] {_get_today_str()}</b>\n\n"
            f"🔥 오늘 상승 테마\n{theme_summary}\n\n"
            f"─────────────────────\n"
            f"아래 종목을 <b>오늘 종가(15:20~15:30)</b>에 매수하고\n"
            f"내일 <b>08:00 시간외</b> 또는 <b>09:00 본장 시작</b> 후 급등 시 매도"
        )
        send_message(header)

        # 4. 종목별 리포트 생성 + 전송
        from stock.analyzer import analyze_swing
        from news.news_db import search_news

        for i, stock in enumerate(screened, 1):
            code = stock["stock_code"]
            name = stock["name"]

            news_snippets = await loop.run_in_executor(
                None, lambda n=name: search_news(n, limit=5)
            )

            report = await analyze_swing(stock, news_snippets)
            prefix = f"<b>[{i}/{len(screened)}]</b> "

            # 4096자 초과 시 분할
            full = prefix + report
            if len(full) <= 4096:
                send_message(full)
            else:
                send_message(full[:4096])
                remaining = full[4096:]
                while remaining:
                    send_message(remaining[:4096])
                    remaining = remaining[4096:]

        send_message(
            "✅ <b>추천 완료</b>\n\n"
            "⚠️ <b>매매 원칙 리마인드</b>\n"
            "• 진입 전 반드시 <b>-5% 손절 조건주문</b> 설정\n"
            "• 한 종목에 시드의 <b>51% 이상 투자 금지</b>\n"
            "• 매도는 <b>20% 단위 분할매도</b>"
        )

    except Exception as e:
        import traceback
        traceback.print_exc()
        send_message(f"❌ 추천 생성 중 오류: {e}")


def _get_today_str() -> str:
    from datetime import datetime
    return datetime.now(tz=_KST).strftime("%Y-%m-%d (%a)")


def setup_jobs(application):
    job_queue = application.job_queue

    job_queue.run_daily(job_overnight_summary,    time=time(7, 0,  tzinfo=_KST), name="새벽속보요약")
    job_queue.run_daily(job_rss_check,            time=time(7, 0,  tzinfo=_KST), name="RSS체크")
    job_queue.run_daily(job_swing_recommendation, time=time(15, 0, tzinfo=_KST), name="오버나이트추천")

    print("✅ 자동 스케줄 등록 완료!")
    print("   - 07:00 새벽 속보 요약 + RSS 브리핑")
    print("   - 15:00 오버나이트 스윙 종목 추천")
