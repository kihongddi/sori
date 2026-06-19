"""Archived 19:30 evening signal scan.

Archived on 2026-06-19 at the user's request because the DM was not useful in
the current workflow. This module is not imported or scheduled by SORI.

To restore it, move the job back into `news.scheduler`, register it in
`setup_jobs()`, and remove it from `boot_catchup._DISABLED_JOBS`.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import pytz

from news.scheduler_state import record_job_run as _record_job_run
from telegram_bot.sender import send_message
from utils.market_calendar import is_market_day

logger = logging.getLogger("sori.archive.disabled.evening_signal_job")

_KST = pytz.timezone("Asia/Seoul")
_WEEKDAYS = (0, 1, 2, 3, 4)
_evening_signal_running: bool = False


def _run_sync(func, *args):
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(None, func, *args)


def _parse_at_to_kst(at: str) -> datetime | None:
    if not at:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(str(at), fmt)
            dt_utc = pytz.UTC.localize(dt)
            return dt_utc.astimezone(_KST)
        except Exception:
            continue
    return None


def _get_news_after_1530(name: str, theme: str = "", limit: int = 300) -> list[dict]:
    """Filter today's news after 15:30 by stock name or theme."""
    from news.news_db import get_news_since

    now = datetime.now(tz=_KST)
    start = now.replace(hour=15, minute=30, second=0, microsecond=0)
    rows = get_news_since(1, limit, 15)
    out: list[dict] = []
    for n in rows:
        at_dt = _parse_at_to_kst(str(n.get("at", "")))
        if at_dt and at_dt < start:
            continue
        title = n.get("title", "") or ""
        body = n.get("body", "") or ""
        text = f"{title} {body}"
        if name and name in text:
            out.append(n)
            continue
        if theme and theme in text:
            out.append(n)
    return out


def _score_unusual_stock(stock: dict, news_items: list[dict], weight_adj: dict) -> dict:
    from stock.strategy_score import score_stock

    texts = [f"{n.get('title','')} {n.get('body','')}" for n in news_items]
    return score_stock(stock, texts, adaptive=weight_adj)


async def job_swing_recommendation_evening(context=None):
    """19:30 archived evening signal scan."""
    global _evening_signal_running
    now = datetime.now(tz=_KST)
    if now.weekday() not in _WEEKDAYS or not is_market_day(now):
        return
    if _evening_signal_running:
        logger.warning("archived evening signal duplicate call skipped")
        return
    _evening_signal_running = True
    logger.info("[archived] job_swing_recommendation_evening start")
    loop = asyncio.get_event_loop()
    try:
        from news.scheduler import _market_tag
        from stock.backtest import get_adaptive_weight_adjustments
        from stock.screener import screen_stocks
        from stock.theme_mapper import get_rising_themes, get_top_theme_stocks

        themes = await loop.run_in_executor(None, lambda: get_rising_themes(min_diff=2.0, limit=8))
        if not themes:
            await _run_sync(
                send_message,
                "🌙 <b>[19:30 야간 시그널]</b> 상승 테마 데이터를 가져오지 못해 분석을 건너뜁니다.\n"
                "키움 토큰/연결 상태를 확인해 주세요.",
            )
            return

        candidates = await loop.run_in_executor(
            None,
            lambda: get_top_theme_stocks(top_themes=8, min_theme_diff=2.0, themes=themes),
        )
        if not candidates:
            await _run_sync(
                send_message,
                "🌙 <b>[19:30 야간 시그널]</b> 테마 종목 데이터를 가져오지 못해 분석을 건너뜁니다.\n"
                "키움 토큰/연결 상태를 확인해 주세요.",
            )
            return

        buckets = await loop.run_in_executor(
            None,
            lambda: screen_stocks(candidates, main_top_n=20, high_risk_top_n=10, bucket_mode="legacy"),
        )
        universe = buckets.get("main", []) + buckets.get("high_risk", [])
        if not universe:
            await _run_sync(
                send_message,
                "🌙 <b>[19:30 야간 시그널]</b> 스크리닝 가능한 종목이 없어 분석을 건너뜁니다.",
            )
            return

        weight_adj = await loop.run_in_executor(None, get_adaptive_weight_adjustments)
        cutoff = 45.0
        scored = []
        for s in universe:
            news_items = await loop.run_in_executor(
                None,
                lambda n=s.get("name", ""), t=s.get("theme", ""): _get_news_after_1530(n, t),
            )
            score = _score_unusual_stock(s, news_items, weight_adj)
            scored.append((s, score))
        scored.sort(key=lambda x: x[1]["total"], reverse=True)
        top = [item for item in scored if item[1]["total"] >= cutoff][:3]
        report_top = scored[:5]

        lines = [
            "🌙 <b>[19:30 야간 시그널]</b>",
            f"선정 기준: 총점 {cutoff:.0f}점 이상 (총점=뉴스+수급+퀀트+테마+리스크)",
            f"점수 기준: 뉴스0·수급25·퀀트5·테마50·리스크(-20) / 적응샘플 {weight_adj.get('sample',0)}건",
            "",
        ]
        if top:
            lines.append("✅ 기준 통과 종목 (내일 시초 갭상 가능성 후보, 참고용)")
            lines.append("")
            for i, (s, sc) in enumerate(top, 1):
                tag = _market_tag(s.get("name", ""), s.get("stock_code", ""), s)
                lines.append(
                    f"{i}) <b>{tag} {s.get('name','?')}({s.get('stock_code','')})</b> — {sc['total']}점\n"
                    f"   뉴스 {sc['news']} / 수급 {sc['flow']} / 퀀트 {sc['quant']} / 테마 {sc['theme']} / 리스크 {sc['risk']}\n"
                    f"   거래량 {s.get('volume_ratio20',0)}배 | RSI {s.get('rsi',0)} | 테마 {s.get('theme','')}({s.get('theme_diff',0):+.1f}%) | 뉴스 {sc.get('news_count',0)}건"
                )
        else:
            lines.append("⚠️ 기준 통과 종목 없음")
            lines.append("아래는 상위 후보 분석 리포트입니다. (부족 점수 함께 표시)")
            lines.append("")

        lines.append("")
        lines.append("📊 상위 후보 분석 리포트 (Top 5)")
        lines.append("")
        for i, (s, sc) in enumerate(report_top, 1):
            gap = round(cutoff - float(sc["total"]), 1)
            gap_text = "통과" if gap <= 0 else f"{gap}점 부족"
            tag = _market_tag(s.get("name", ""), s.get("stock_code", ""), s)
            lines.append(
                f"{i}) <b>{tag} {s.get('name','?')}({s.get('stock_code','')})</b> — {sc['total']}점 ({gap_text})\n"
                f"   뉴스 {sc['news']} / 수급 {sc['flow']} / 퀀트 {sc['quant']} / 테마 {sc['theme']} / 리스크 {sc['risk']}\n"
                f"   거래량 {s.get('volume_ratio20',0)}배 | RSI {s.get('rsi',0)} | 테마 {s.get('theme','')}({s.get('theme_diff',0):+.1f}%) | 뉴스 {sc.get('news_count',0)}건"
            )
        await _run_sync(send_message, "\n".join(lines))
    except Exception as e:
        logger.warning("archived 19:30 evening signal failed: %s", e, exc_info=True)
    finally:
        _evening_signal_running = False
        _record_job_run("job_swing_recommendation_evening")
