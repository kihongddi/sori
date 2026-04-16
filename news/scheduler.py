# scheduler.py
# 자동 스케줄 관리
#
# 타임라인:
#   07:00 — 새벽 속보 요약 (00:00~07:00 버퍼) + RSS 뉴스 브리핑
#   15:00 — 오버나이트 스윙 종목 추천 (핀업 테마 + 뉴스 분석)

import asyncio
from datetime import time
from telegram.ext import ContextTypes
from news.rss import get_rss_news
from news.collector import _send_rss_briefing
from news.summarizer import summarize_catchup
from telegram_bot.sender import send_message
import pytz

_sent_rss_hashes = set()
_KST = pytz.timezone("Asia/Seoul")


def _run_sync(func, *args):
    """동기 함수를 executor에서 실행 (이벤트 루프 블로킹 방지)."""
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(None, func, *args)


async def job_overnight_summary(context: ContextTypes.DEFAULT_TYPE):
    """매일 07:00 — 새벽(00:00~07:00) 동안 버퍼에 쌓인 속보 요약"""
    from news.channel_reader import flush_overnight_buffer
    items = flush_overnight_buffer()

    texts = [f"[{item['topic']}] {item['text']}" for item in items if item.get("text")]
    if not texts:
        return

    # AI 요약은 무거운 블로킹 호출 → executor
    summary = await _run_sync(summarize_catchup, texts)
    if summary:
        await _run_sync(send_message, f"🌙 <b>[새벽 속보 요약 {len(texts)}건]</b>\n\n{summary}")


async def job_rss_check(context: ContextTypes.DEFAULT_TYPE):
    """매일 07:00 — RSS 뉴스 브리핑"""
    articles = await _run_sync(get_rss_news, 30)

    new_articles = [a for a in articles if a.get("hash") and a["hash"] not in _sent_rss_hashes]
    for a in new_articles:
        _sent_rss_hashes.add(a["hash"])

    if new_articles:
        await _run_sync(_send_rss_briefing, new_articles)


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
    loop = asyncio.get_event_loop()

    await _run_sync(send_message, "⏳ <b>[15:00 오버나이트 추천]</b> 오늘 테마 분석 중...")

    try:
        # 1. 테마 + 구성 종목 수집
        from stock.theme_scanner import get_top_theme_stocks, get_rising_themes
        candidates = await loop.run_in_executor(
            None, lambda: get_top_theme_stocks(top_themes=5, min_theme_diff=3.0)
        )

        if not candidates:
            await _run_sync(send_message, "⚠️ 오늘 상승 테마가 없거나 데이터를 가져올 수 없어요.")
            return

        # 2. 스크리닝 — 2-bucket (메인 + 상한가 고위험)
        from stock.screener import screen_stocks
        buckets = await loop.run_in_executor(
            None, lambda: screen_stocks(candidates, main_top_n=5, sanghan_top_n=3)
        )

        main_stocks    = buckets.get("main", [])
        sanghan_stocks = buckets.get("sanghan", [])

        if not main_stocks and not sanghan_stocks:
            await _run_sync(send_message, "⚠️ 오늘은 스크리닝 조건을 통과한 종목이 없어요. (거래대금 50억↑, 거래량 2배↑)")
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
            f"오늘 종가(15:20~15:30) 매수 → 내일 <b>08:00 프장</b> 또는 <b>09:00 본장</b> 급등 시 매도\n\n"
            f"📌 메인 추천 {len(main_stocks)}종목 (테마 2차 수혜주) + "
            f"⚠️ 고위험 {len(sanghan_stocks)}종목 (상한가 연속)"
        )
        await _run_sync(send_message, header)

        # 4. 종목별 리포트
        from stock.analyzer import analyze_swing
        from news.news_db import search_news

        async def _send_report(stock, label):
            news_snippets = await loop.run_in_executor(
                None, lambda n=stock["name"]: search_news(n, limit=5)
            )
            report = await analyze_swing(stock, news_snippets)
            full = label + report
            chunks = [full[i:i+4096] for i in range(0, len(full), 4096)]
            for chunk in chunks:
                await _run_sync(send_message, chunk)

        # 추천 기록 → 백테스트용
        from stock.backtest import record_recommendation
        for stock in main_stocks + sanghan_stocks:
            await _run_sync(record_recommendation, stock)

        # 메인 추천
        if main_stocks:
            await _run_sync(send_message, f"━━━━━━━━━━━━━━━━━━━━\n📈 <b>메인 추천 — 테마 2차 수혜주</b>\n(테마는 뜨겁지만 아직 덜 오른 종목)")
            for i, stock in enumerate(main_stocks, 1):
                await _send_report(stock, f"<b>[메인 {i}/{len(main_stocks)}]</b> ")

        # 고위험 상한가
        if sanghan_stocks:
            await _run_sync(send_message,
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⚠️ <b>고위험 — 상한가 연속 도박</b>\n"
                f"(+29~30% 종목 / 내일 갭상승 vs 차익실현 반반)\n"
                f"시드의 10% 이하로만 접근 권장"
            )
            for i, stock in enumerate(sanghan_stocks, 1):
                await _send_report(stock, f"<b>[고위험 {i}/{len(sanghan_stocks)}]</b> ")

        await _run_sync(send_message,
            "✅ <b>추천 완료</b>\n\n"
            "📌 <b>매매 원칙 리마인드</b>\n"
            "1. 진입 전 <b>-5% 손절 조건주문</b> 반드시 설정\n"
            "2. 한 종목 시드의 <b>51% 이상 투자 금지</b>\n"
            "3. 매도는 <b>최대 보유수량 20% 단위</b> 분할매도"
        )

    except Exception as e:
        import traceback
        traceback.print_exc()
        await _run_sync(send_message, f"❌ 추천 생성 중 오류: {e}")


def _get_today_str() -> str:
    from datetime import datetime
    return datetime.now(tz=_KST).strftime("%Y-%m-%d (%a)")


async def job_backtest_evaluate(context: ContextTypes.DEFAULT_TYPE):
    """매일 16:00 — 어제 추천 종목 T+1 결과 평가 + 성적표 전송."""
    from stock.backtest import evaluate_yesterday, get_report

    results = await _run_sync(evaluate_yesterday)
    if not results:
        return  # 어제 추천 없거나 이미 평가됨

    report = await _run_sync(get_report, 7)
    if report:
        await _run_sync(send_message, report)


def setup_jobs(application):
    job_queue = application.job_queue

    job_queue.run_daily(job_overnight_summary,    time=time(7, 0,  tzinfo=_KST), name="새벽속보요약")
    job_queue.run_daily(job_rss_check,            time=time(7, 0,  tzinfo=_KST), name="RSS체크")
    job_queue.run_daily(job_swing_recommendation, time=time(15, 0, tzinfo=_KST), name="오버나이트추천")
    job_queue.run_daily(job_backtest_evaluate,    time=time(16, 0, tzinfo=_KST), name="백테스트평가")

    print("✅ 자동 스케줄 등록 완료!")
    print("   - 07:00 새벽 속보 요약 + RSS 브리핑")
    print("   - 15:00 오버나이트 스윙 종목 추천")
    print("   - 16:00 전일 추천 T+1 백테스트 평가")
