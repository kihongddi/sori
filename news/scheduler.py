# scheduler.py
# 자동 스케줄 관리
#
# 타임라인:
#   07:00 — 새벽 속보 요약 (00:00~07:00 버퍼) + RSS 뉴스 브리핑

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


def setup_jobs(application):
    job_queue = application.job_queue

    job_queue.run_daily(job_overnight_summary, time=time(7, 0, tzinfo=_KST), name="새벽속보요약")
    job_queue.run_daily(job_rss_check,         time=time(7, 0, tzinfo=_KST), name="RSS체크")

    print("✅ 자동 스케줄 등록 완료!")
    print("   - 07:00 새벽 속보 요약 + RSS 브리핑")
