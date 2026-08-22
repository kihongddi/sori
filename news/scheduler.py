# scheduler.py
# 자동 스케줄 관리 — 평일만 실행 (주말 휴장)
#
# 타임라인 (월~금):
#   07:00 — 아침 뉴스 요약 (밤새 텔레그램 채널 뉴스 요약, raw 전송 없음)
#            ※ 월요일은 금~일 주말 뉴스 포함
#   12:00 — 어제 추천 피드백 (종목별 상세 + 학습)
#            ※ 월요일은 금요일 추천 기준 (주말 건너뜀)
#   14:50 — 뉴스 다이제스트 내부 빌드 (메시지 전송 없음, 15:00 스크리너에서 활용)
#   15:00 — 오버나이트 스윙 종목 추천 (테마 뉴스 수집 → 스크리닝 → AI 분석)

import asyncio
import html
import logging
import os
import re
import time as _time_module
from datetime import time, datetime, timedelta
from functools import lru_cache, partial
from typing import Callable
from telegram.ext import ContextTypes
from news.ops_guardrails import ops_inc as _ops_inc
from news.realtime_alerts import REALTIME_INTERVAL_SECONDS, job_realtime_alerts
from news.scheduler_state import is_month_end_kst as _is_month_end_kst
from news.scheduler_state import load_daily_recommendations as _load_daily_recommendations
from news.scheduler_state import load_monthly_report_state as _load_monthly_report_state
from news.scheduler_state import record_job_run as _record_job_run
from news.scheduler_state import save_monthly_report_state as _save_monthly_report_state
from news.scheduler_state import save_today_filter_audit as _save_today_filter_audit
from news.scheduler_state import save_today_recommendations as _save_today_recommendations
from news.summarizer import summarize_catchup
from telegram_bot.sender import send_message, send_message_ok, send_status_alert
from utils.market_calendar import is_market_day
from utils.ai_output_guard import has_prompt_draft_artifacts
import pytz

logger = logging.getLogger("sori.scheduler")

_KST = pytz.timezone("Asia/Seoul")
_WEEKDAYS = (0, 1, 2, 3, 4)  # 월~금 (python-telegram-bot: 0=Mon, 6=Sun)
_swing_reco_running: bool = False


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


_SWING_DM_BUILD_GAP_SEC = _env_float(
    "SORI_SWING_DM_BUILD_GAP_SEC",
    _env_float("SORI_SWING_DM_SEND_GAP_SEC", 30.0),
)

# Archived on 2026-06-09: keep job_morning_review available, but do not
# schedule or catch it up until the user wants the morning news report back.
ENABLE_MORNING_NEWS_REPORT = False


def _run_sync(func, *args):
    """동기 함수를 executor에서 실행 (이벤트 루프 블로킹 방지)."""
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(None, func, *args)


def _plain_text_from_html(text: str) -> str:
    """HTML 전송 실패 시 태그를 제거하고 특수문자를 안전하게 보낸다."""
    plain = re.sub(r"<[^>]*>", "", str(text or ""))
    return html.escape(html.unescape(plain), quote=False)


async def _send_with_plain_fallback(text: str, *, label: str = "telegram message") -> bool:
    """HTML 전송 실패 시 일반 텍스트로 한 번 더 보낸다."""
    sent = await _run_sync(send_message_ok, str(text or ""))
    if sent:
        return True
    logger.warning("%s HTML 전송 실패 — 일반 텍스트로 재전송", label)
    return bool(await _run_sync(send_message_ok, _plain_text_from_html(text)))


async def _wait_before_swing_dm_build(
    *,
    label: str = "15:00 swing message",
    state: dict[str, float] | None = None,
    gap_sec: float | None = None,
) -> float:
    """15:00 오버나이트 DM은 생성 작업 시작 자체를 일정 간격으로 늦춘다."""
    pacing = state if state is not None else {}
    gap = _SWING_DM_BUILD_GAP_SEC if gap_sec is None else float(gap_sec)
    last_started_at = float(pacing.get("last_build_started_at") or 0.0)
    if gap > 0 and last_started_at > 0:
        wait_sec = gap - (_time_module.monotonic() - last_started_at)
        if wait_sec > 0:
            logger.info("15:00 DM 생성 시작 간격 대기: %.1f초 (%s)", wait_sec, label)
            await asyncio.sleep(wait_sec)
    pacing["last_build_started_at"] = _time_module.monotonic()
    return float(pacing["last_build_started_at"])


async def _wait_until_swing_dm_build_window_elapsed(
    started_at: float,
    *,
    label: str = "15:00 swing message",
    gap_sec: float | None = None,
) -> None:
    """종목별 15:00 DM은 최소 생성 시간을 채운 뒤 전송한다."""
    gap = _SWING_DM_BUILD_GAP_SEC if gap_sec is None else float(gap_sec)
    if gap <= 0:
        return
    wait_sec = gap - (_time_module.monotonic() - float(started_at or 0.0))
    if wait_sec > 0:
        logger.info("15:00 DM 생성 슬롯 마무리 대기: %.1f초 (%s)", wait_sec, label)
        await asyncio.sleep(wait_sec)


async def _send_swing_dm_with_gap(
    text: str,
    *,
    label: str = "15:00 swing message",
    state: dict[str, float] | None = None,
    gap_sec: float | None = None,
) -> bool:
    """정적/저장본 DM도 같은 생성 시작 간격 정책을 거친 뒤 보낸다."""
    pacing = state if state is not None else {}
    await _wait_before_swing_dm_build(label=label, state=pacing, gap_sec=gap_sec)
    return await _send_with_plain_fallback(text, label=label)


def _dedupe_stocks_by_code(items: list[dict]) -> list[dict]:
    """같은 종목이 중복 포함된 경우 첫 항목만 유지."""
    out: list[dict] = []
    seen: set[str] = set()
    for row in items or []:
        code = _display_stock_code(row.get("stock_code") or row.get("code") or "")
        if not code:
            out.append(row)
            continue
        if code in seen:
            continue
        seen.add(code)
        out.append(row)
    return out


def _display_stock_code(code: object) -> str:
    """텔레그램/요약 표시용 종목코드는 KRX 6자리로 정리한다."""
    c = str(code or "").strip()
    if "_" in c:
        c = c.split("_", 1)[0]
    return c


@lru_cache(maxsize=4096)
def _is_nxt_code(code: str) -> bool:
    try:
        from stock.data import is_nxt_eligible
        return bool(is_nxt_eligible(code))
    except Exception:
        return False


def _market_tag(name: str = "", code: str = "", payload: dict | None = None) -> str:
    payload = payload or {}
    code_s = str(code or "").strip()
    th = payload.get("trading_hours")
    if isinstance(th, dict) and "nxt" in th:
        if bool(th.get("nxt")):
            return "[NXT]"
        if code_s and _is_nxt_code(code_s):
            return "[NXT]"
        return "[KRX]"
    if code_s and _is_nxt_code(code_s):
        return "[NXT]"
    if payload.get("market_tag") in ("[NXT]", "[KRX]"):
        return str(payload.get("market_tag"))
    return "[KRX]"


def _to_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _seed_allocation_for_recommendations(items: list[dict]) -> list[dict]:
    """
    추천된 종목끼리 당일 매매 시드 100%를 전부 배분한다.
    현금/관찰 비중을 만들지 않고, 저유동성은 비중만 줄여 다른 추천으로 재분배한다.
    """
    if not items:
        return []

    rows: list[dict] = []
    for idx, item in enumerate(items):
        bucket = str(item.get("bucket") or item.get("two_way_bucket") or "").lower()
        if bucket == "main":
            bucket_factor = 1.25
        elif item.get("diversification_fill") or item.get("engine_reason") == "mixed_diversification_fill":
            bucket_factor = 0.75
        else:
            bucket_factor = 0.90

        profile = _exit_liquidity_profile(item)
        liquidity_factor = {
            "A": 1.15,
            "B": 1.00,
            "C": 0.75,
            "D": 0.55,
        }.get(profile["grade"], 0.75)
        score = (
            _optional_float(item.get("selection_score"))
            or _optional_float(item.get("screen_score_effective"))
            or _optional_float(item.get("screen_score"))
            or _optional_float(item.get("overnight_edge_score"))
            or 1.0
        )
        raw = max(1.0, score) * bucket_factor * liquidity_factor
        rows.append({"idx": idx, "raw": raw, "profile": profile})

    raw_sum = sum(x["raw"] for x in rows) or 1.0
    allocations = [round(x["raw"] / raw_sum * 100.0, 1) for x in rows]
    diff = round(100.0 - sum(allocations), 1)
    if allocations:
        best_i = max(range(len(rows)), key=lambda i: rows[i]["raw"])
        allocations[best_i] = round(allocations[best_i] + diff, 1)

    out: list[dict] = []
    for row, pct in zip(rows, allocations):
        out.append(
            {
                "idx": row["idx"],
                "pct": pct,
                "raw": row["raw"],
                "profile": row["profile"],
            }
        )
    return out


def _seed_allocation_map(items: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in _seed_allocation_for_recommendations(items):
        item = items[row["idx"]]
        code = _display_stock_code(item.get("stock_code") or item.get("code") or "")
        key = code or str(row["idx"])
        out[key] = row
    return out


def _fmt_seed_pct(value: object) -> str:
    try:
        pct = float(value)
    except (TypeError, ValueError):
        return "미확인"
    if abs(pct - round(pct)) < 0.05:
        return f"{pct:.0f}%"
    return f"{pct:.1f}%"


def _news_policy_text(item: dict) -> str:
    score = item.get("score_breakdown") or {}
    weights = score.get("weights") if isinstance(score, dict) else {}
    factors = score.get("factors") if isinstance(score, dict) else {}
    news_weight = _optional_float((weights or {}).get("news")) if isinstance(weights, dict) else None
    news_score = _optional_float(score.get("news")) if isinstance(score, dict) else None
    neg_hits = int(_to_float((factors or {}).get("negative_news_hits"), 0.0)) if isinstance(factors, dict) else 0
    news_count = int(_to_float(score.get("news_count") or item.get("news_count") or len(item.get("news_issues") or []), 0.0))

    if news_weight is None:
        news_weight = 0.0
    if news_score is None:
        news_score = 0.0

    if neg_hits > 0 or any("악재" in str(x) for x in (item.get("risk_warnings") or [])):
        return f"점수 가산 {news_score:.0f}점 / 악재 {max(1, neg_hits)}건은 리스크로만 확인"
    if news_count > 0:
        return f"점수 가산 {news_score:.0f}점 / 뉴스 {news_count}건은 참고만, 악재 여부만 확인"
    return f"점수 가산 {news_score:.0f}점 / 뉴스 없음 또는 미확인"


def _fmt_signed_qty(value: object) -> str:
    v = _optional_float(value)
    if v is None:
        return "미확인"
    return f"{v:+,.0f}"


def _sign(value: object) -> int:
    v = _optional_float(value)
    if v is None:
        return 0
    if v > 0:
        return 1
    if v < 0:
        return -1
    return 0


def _investor_flip_lines(item: dict, ctx: dict | None = None) -> list[str]:
    """15시 저장 수급과 20시 재조회 수급의 +/- 전환만 짧게 표시한다."""
    ctx = ctx or {}
    after = ctx.get("investor_after") or ctx.get("investor") or {}
    if not isinstance(after, dict) or not after:
        return []
    labels = (
        ("foreign", "외국인", "inv_foreign"),
        ("inst", "기관", "inv_inst"),
        ("indiv", "개인", "inv_indiv"),
    )
    out: list[str] = []
    for key, label, saved_key in labels:
        before = item.get(saved_key)
        now = after.get(key)
        s0 = _sign(before)
        s1 = _sign(now)
        if s0 > 0 and s1 < 0:
            out.append(f"{label} +→- ({_fmt_signed_qty(before)}→{_fmt_signed_qty(now)})")
        elif s0 < 0 and s1 > 0:
            out.append(f"{label} -→+ ({_fmt_signed_qty(before)}→{_fmt_signed_qty(now)})")
    return out


def _exit_liquidity_profile(item: dict, ctx: dict | None = None) -> dict:
    ctx = ctx or {}
    daily = ctx.get("daily") or {}
    trading_value = _optional_float(item.get("trading_value")) or 0.0
    volume_ratio = (
        _optional_float(daily.get("volume_ratio20"))
        or _optional_float(item.get("volume_ratio20"))
        or 0.0
    )
    strength = _optional_float(item.get("execution_strength")) or 50.0
    market_tag = str(ctx.get("market_tag") or _market_tag(item.get("name", ""), _display_stock_code(item.get("stock_code")), item))

    score = 0.0
    reasons: list[str] = []
    if trading_value >= 50_000_000_000:
        score += 40
        reasons.append("거래대금 충분")
    elif trading_value >= 10_000_000_000:
        score += 30
        reasons.append("거래대금 보통")
    elif trading_value >= 5_000_000_000:
        score += 20
        reasons.append("거래대금 얇음")
    elif trading_value > 0:
        score += 8
        reasons.append("거래대금 부족")
    else:
        score += 5
        reasons.append("거래대금 미확인")

    if volume_ratio >= 3.0:
        score += 22
        reasons.append("거래량 강함")
    elif volume_ratio >= 1.5:
        score += 16
        reasons.append("거래량 보통")
    elif volume_ratio >= 1.0:
        score += 10
        reasons.append("거래량 약함")
    else:
        score += 4
        reasons.append("거래량 미달")

    if strength >= 100:
        score += 20
        reasons.append("체결강도 양호")
    elif strength >= 60:
        score += 12
        reasons.append("체결강도 보통")
    elif strength > 0:
        score += 4
        reasons.append("체결강도 약함")
    else:
        score += 6
        reasons.append("체결강도 미확인")

    orderbook_note = "호가 미확인"
    orderbook = ctx.get("orderbook") or {}
    if isinstance(orderbook, dict) and orderbook:
        spread_pct = _optional_float(orderbook.get("spread_pct"))
        bid_value = _optional_float(orderbook.get("bid_value"))
        if spread_pct is not None and spread_pct <= 0.25:
            score += 8
            orderbook_note = f"호가 양호({spread_pct:.2f}%)"
        elif spread_pct is not None and spread_pct <= 0.60:
            score += 5
            orderbook_note = f"호가 보통({spread_pct:.2f}%)"
        elif spread_pct is not None:
            score += 1
            orderbook_note = f"호가 넓음({spread_pct:.2f}%)"
        if bid_value and bid_value >= 50_000_000:
            score += 5
            orderbook_note += ", 매수잔량 양호"

    if market_tag == "[NXT]":
        score += 5
        reasons.append("NXT 장초반 가능")
    else:
        score += 2
        reasons.append("KRX 09시 중심")

    score = max(0.0, min(100.0, score))
    if score >= 75:
        grade, label = "A", "쉬움"
        tip = "일반 분할매도 가능. 첫 호가 체결 흐름만 확인합니다."
    elif score >= 55:
        grade, label = "B", "보통"
        tip = "20% 안팎 분할매도. 미체결이면 가격을 빨리 조정합니다."
    elif score >= 35:
        grade, label = "C", "어려움"
        tip = "지정가 전량 매도 금지. 10~20% 단위로 쪼개고 1~2분 미체결 시 낮춰 잡습니다."
    else:
        grade, label = "D", "매우 어려움"
        tip = "큰 시드 금지. 장초반에는 체결 우선으로 작게 나누고 욕심 호가는 피합니다."

    return {
        "score": round(score, 1),
        "grade": grade,
        "label": label,
        "reason": " / ".join(reasons[:4]),
        "tip": tip,
        "orderbook_note": orderbook_note,
        "trading_value": trading_value,
        "volume_ratio20": volume_ratio,
        "execution_strength": strength,
    }


def _seed_line_for_item(item: dict, allocation_map: dict[str, dict]) -> str:
    code = _display_stock_code(item.get("stock_code") or item.get("code") or "")
    row = allocation_map.get(code) or {}
    pct = _fmt_seed_pct(row.get("pct"))
    profile = row.get("profile") or _exit_liquidity_profile(item)
    return f"- 권장 시드: {pct} | 매도 난이도 {profile['grade']}({profile['label']})"


def _compact_sell_tip(profile: dict) -> str:
    grade = str(profile.get("grade") or "")
    if grade in {"C", "D"}:
        return "10~20%씩 분할, 미체결 시 1~2분 안에 가격 조정"
    if grade == "B":
        return "20% 안팎 분할, 첫 체결 흐름 확인"
    return "일반 분할매도 가능"


def _saved_swing_recommendation_item_lines(
    item: dict,
    index: int,
    allocation_map: dict[str, dict],
) -> list[str]:
    name = html.escape(str(item.get("name") or "?"), quote=False)
    code = html.escape(_display_stock_code(item.get("stock_code")), quote=False)
    bucket = "메인" if str(item.get("bucket") or "").lower() == "main" else "위험"
    market_tag = html.escape(
        _market_tag(str(item.get("name") or ""), str(item.get("stock_code") or ""), item),
        quote=False,
    )
    theme = html.escape(str(item.get("theme") or ""), quote=False)
    price = int(_to_float(item.get("current_price") or item.get("entry_price_locked")))
    score = _to_float(item.get("screen_score"))
    volume_ratio = _to_float(item.get("volume_ratio20"))
    inv_foreign = int(_to_float(item.get("inv_foreign")))
    inv_inst = int(_to_float(item.get("inv_inst")))
    inv_indiv = int(_to_float(item.get("inv_indiv")))
    warnings = item.get("risk_warnings") or []
    warnings_text = " / ".join(html.escape(str(x), quote=False) for x in warnings[:2]) if warnings else "특이 없음"
    map_key = _display_stock_code(item.get("stock_code"))
    profile = (allocation_map.get(map_key) or {}).get("profile") or _exit_liquidity_profile(item)
    tv = _fmt_money(profile.get("trading_value"), fallback="미확인")
    row = allocation_map.get(map_key) or {}

    return [
        f"{index}. <b>[{bucket}] {market_tag} {name}({code})</b>" + (f" / {theme}" if theme else ""),
        f"- 시드 {_fmt_seed_pct(row.get('pct'))} / 매도 {profile['grade']}({profile['label']})",
        f"- 기준가 {price:,}원 / 점수 {score:.1f}",
        f"- 유동성 {tv}, 거래량 {volume_ratio:.2f}배, 체결강도 {profile.get('execution_strength', 0):.1f}",
        f"- 수급: 외국인 {inv_foreign:+,} / 기관 {inv_inst:+,} / 개인 {inv_indiv:+,}",
        f"- 매도: {html.escape(_compact_sell_tip(profile), quote=False)}",
        f"- 주의: {warnings_text}",
    ]


def _format_saved_swing_recommendations_summary(
    items: list[dict],
    *,
    rec_date_iso: str,
    notice: str = "",
) -> str:
    """
    저장된 15시 추천을 안전하게 재전송할 때 쓰는 요약문.
    셸/PowerShell에 한글 문장을 직접 넣지 않아도 되도록 코드 안에서 UTF-8 문자열을 만든다.
    """
    lines = [f"📌 <b>[15:00 추천]</b> {html.escape(rec_date_iso, quote=False)}"]
    if notice:
        lines.append(html.escape(str(notice), quote=False))
    lines.append("")

    if not items:
        lines.append("저장된 승인 추천이 없습니다. DB·JSON 저장 상태를 확인해 주세요.")
        return "\n".join(lines)

    allocation_map = _seed_allocation_map(items)

    for i, item in enumerate(items, 1):
        lines.extend(_saved_swing_recommendation_item_lines(item, i, allocation_map))
        lines.append("")

    lines.append("기준: 다음 거래일 장초반 짧게 정리.")
    return "\n".join(lines)


def _format_saved_swing_recommendation_item_message(
    item: dict,
    *,
    index: int,
    total: int,
    rec_date_iso: str,
    allocation_map: dict[str, dict],
) -> str:
    lines = [
        f"📌 <b>[15:00 추천 재전송]</b> {html.escape(rec_date_iso, quote=False)} ({index}/{total})",
        "",
        *_saved_swing_recommendation_item_lines(item, index, allocation_map),
        "",
        "기준: 다음 거래일 장초반 짧게 정리.",
    ]
    return "\n".join(lines)


async def resend_saved_swing_recommendations(rec_date_iso: str | None = None) -> bool:
    """
    저장된 15시 승인 추천을 안전하게 재전송한다.
    사용 예:
      py -c "import asyncio; from news.scheduler import resend_saved_swing_recommendations; asyncio.run(resend_saved_swing_recommendations('2026-05-27'))"
    """
    rec_date_iso = rec_date_iso or datetime.now(tz=_KST).strftime("%Y-%m-%d")
    store = _load_daily_recommendations()
    items = (store.get(rec_date_iso) or {}).get("items") or []
    if not items:
        text = _format_saved_swing_recommendations_summary(
            items,
            rec_date_iso=rec_date_iso,
        )
        return await _send_with_plain_fallback(text, label="15:00 saved recommendation resend")

    state: dict[str, float] = {}
    gap = max(0.0, _SWING_DM_BUILD_GAP_SEC)
    header = (
        f"📌 <b>[15:00 추천 재전송]</b> {html.escape(rec_date_iso, quote=False)}\n"
        f"저장본 기준 {len(items)}종목을 {gap:.0f}초 간격으로 다시 보냅니다."
    )
    ok_all = await _send_swing_dm_with_gap(
        header,
        label="15:00 saved recommendation resend header",
        state=state,
    )
    allocation_map = _seed_allocation_map(items)
    for i, item in enumerate(items, 1):
        text = _format_saved_swing_recommendation_item_message(
            item,
            index=i,
            total=len(items),
            rec_date_iso=rec_date_iso,
            allocation_map=allocation_map,
        )
        ok_all = bool(await _send_swing_dm_with_gap(
            text,
            label=f"15:00 saved recommendation resend {i}",
            state=state,
        )) and ok_all
    return ok_all


def _swing_ai_body_for_verdict(full_report: str) -> str:
    """
    analyze_swing()이 AI 답변 앞에 붙이는 📈 종목 카드(요약)를 제외하고,
    '오버나이트 진입 판단'이 나오는 줄부터 끝까지만 반환한다.
    (보류 근거 추출·키워드 검사·승인 요약이 카드 줄에 묶이지 않게 함)
    """
    text = str(full_report or "").strip()
    if not text:
        return ""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if "오버나이트 진입 판단" in line:
            return "\n".join(lines[i:]).strip()
    return text


def _parse_swing_entry_verdict(report: str) -> str:
    """
    AI 리포트 첫 판정 줄만 읽어 buy/hold/risk/unknown 으로 변환한다.
    본문에 '위험'이라는 단어가 있어도 첫 줄이 '매수 적합'이면 승인 후보로 둔다.
    """
    body = _swing_ai_body_for_verdict(report)
    if not body:
        return "unknown"

    verdict_re = re.compile(
        r"^\s*(?:[-*•#]+\s*)?오버나이트\s+진입\s+판단\s*:\s*"
        r"(매수\s*적합|보류|위험|매수\s*부적합|진입\s*부적합)"
    )
    for raw_line in body.splitlines():
        line = re.sub(r"<[^>]*>", "", raw_line).strip()
        if not line:
            continue
        match = verdict_re.match(line)
        if not match:
            continue
        verdict_text = re.sub(r"\s+", " ", match.group(1)).strip()
        if verdict_text == "매수 적합":
            return "buy"
        if verdict_text in {"보류", "매수 부적합", "진입 부적합"}:
            return "hold"
        if verdict_text == "위험":
            return "risk"
    return "unknown"


def _is_swing_ai_rejected(report: str) -> bool:
    """정확한 매수 적합 형식만 승인하고 보류/위험/형식오류는 제외한다."""
    return _parse_swing_entry_verdict(report) != "buy"


def _extract_reject_reason(report: str) -> str:
    """
    AI 보류 판단 시 '판단 근거' 섹션을 추출.
    첫 줄(판단 선언) + 섹션 1 내용(근거 서술)을 합쳐서 반환.
    호출 전에 _swing_ai_body_for_verdict()로 카드 헤더를 제거한 문자열을 넣는 것을 권장.
    """
    if not report:
        return "AI 판정: 보류 (상세 이유 없음)"

    lines = report.splitlines()
    verdict_line = next((l for l in lines if l.strip()), "오버나이트 진입 판단: 보류")

    body_lines = []
    in_section1 = False
    for line in lines[1:]:
        stripped = line.strip()
        if stripped.startswith("1.") and "판단" in stripped:
            in_section1 = True
            continue
        if in_section1:
            if (stripped.startswith("2.") or
                    stripped.startswith("##") or
                    stripped.startswith("---")):
                break
            if stripped:
                body_lines.append(stripped)
            if len(body_lines) >= 8:
                break

    reason_body = "\n".join(body_lines) if body_lines else report[len(verdict_line):500].strip()
    return f"{verdict_line}\n\n{reason_body}" if reason_body else verdict_line


_PROMPT_LEAK_PATTERNS = (
    "한자",
    "漢字",
    "chinese",
    "english",
    "answer in korean",
    "do not",
    "don't",
    "system instruction",
    "system prompt",
    "as an ai",
    "rules",
    "rule:",
    "must not",
    "must be",
    "we need",
    "we need to",
    "need to produce",
    "following constraints",
    "constraints:",
    "ensure total",
    "total length",
    "characters",
    "including spaces",
    "let's aim",
    "let's draft",
    "then sections",
    "sections each",
    "we must include",
    "must include sections",
    "including entry",
    "targets",
    "incorporate data",
    "based on data",
    "current price",
    "target +3",
    "target +5",
    "stop loss",
    "절대 사용",
    "작성하세요",
    "답변해",
)

_MODEL_SPECIAL_TOKEN_RE = re.compile(
    r"(?i)(?:"
    r"<\s*/?\s*(?:pad|unk|mask|eos|bos|cls|sep)\s*>"
    r"|&lt;\s*/?\s*(?:pad|unk|mask|eos|bos|cls|sep)\s*&gt;"
    r"|\[(?:PAD|UNK|MASK|EOS|BOS|CLS|SEP)\]"
    r"|<\|[^>|]{1,40}\|>"
    r")"
)


def _has_model_artifact_text(text: str) -> bool:
    body = str(text or "")
    if not body:
        return False
    if _MODEL_SPECIAL_TOKEN_RE.search(body):
        return True
    lowered = f" {body.lower()} "
    standalone_de = len(re.findall(r"(?<![a-z])de(?![a-z])", lowered))
    hangul_count = len(re.findall(r"[가-힣]", body))
    return hangul_count >= 8 and standalone_de >= 4


def _strip_prompt_leak_lines(text: str) -> str:
    """AI가 내부 작성 규칙을 본문에 섞어 보내는 경우 전송 전에 제거한다."""
    kept: list[str] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if _has_model_artifact_text(line):
            continue
        if has_prompt_draft_artifacts(line):
            continue
        lower = line.lower()
        if any(token in lower for token in _PROMPT_LEAK_PATTERNS):
            continue
        kept.append(raw)
    return "\n".join(kept).strip()


_COMPACT_SECTION_HEADINGS = {
    "오버나이트 진입 판단",
    "테마 모멘텀",
    "단기 기술 분석",
    "거래량/체결강도 해석",
    "거래량 체결강도 해석",
    "매매 전략",
    "뉴스/이슈 연결",
    "뉴스 이슈 연결",
    "리스크 요인",
}


def _trim_compact_sentence(text: str, *, max_chars: int = 160) -> str:
    """DM 요약 문장은 완성 문장만 채택한다. 길어서 못 줄이면 버린다."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    first_sentence = next(
        (
            m.end()
            for m in re.finditer(r"(?<!\d)[.!?](?=\s|$)|[。！？](?=\s|$)", clean)
            if m.end() >= 20
        ),
        None,
    )
    if first_sentence and first_sentence < len(clean):
        return clean[:first_sentence].strip()
    if len(clean) <= max_chars:
        return clean

    window = clean[: max_chars + 1]
    sentence_ends = [
        m.end()
        for m in re.finditer(r"(?<!\d)[.!?](?=\s|$)|[。！？](?=\s|$)", window)
        if m.end() >= 35
    ]
    if sentence_ends:
        return clean[: sentence_ends[-1]].strip()
    return ""


def _compact_point_from_line(line: str, *, max_chars: int = 160) -> str:
    raw = str(line or "").strip()
    if not raw or re.match(r"^(?:#{1,6}\s*|---+|\d+\s*[.)])", raw):
        return ""
    if _has_model_artifact_text(raw):
        return ""

    clean = raw.lstrip("-• ").strip()
    clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" -•")
    if not clean:
        return ""

    heading_key = re.sub(r"[:：]\s*$", "", clean).strip()
    if heading_key in _COMPACT_SECTION_HEADINGS:
        return ""
    if len(heading_key) <= 18 and not re.search(r"[.!?。！？]|[0-9%원점]", heading_key):
        return ""

    return _trim_compact_sentence(clean, max_chars=max_chars)


def _short_complete_dm_line(text: str, *, max_chars: int, fallback: str) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip(" -•")
    if not clean:
        return fallback
    if len(clean) <= max_chars:
        return clean
    shortened = _trim_compact_sentence(clean, max_chars=max_chars)
    return shortened or fallback


def _compact_swing_report(raw_report: str) -> str:
    """15시 추천 DM용 AI 리포트 압축. 내부 지시문 누출 줄은 제거한다."""
    had_artifact = _has_model_artifact_text(raw_report)
    text = _strip_prompt_leak_lines(raw_report)
    if not text:
        return ""

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""

    verdict = _short_complete_dm_line(
        lines[0],
        max_chars=120,
        fallback="오버나이트 진입 판단: 보류",
    )
    points: list[str] = []
    for ln in lines[1:]:
        clean = _compact_point_from_line(ln)
        if not clean:
            continue
        points.append(clean)
        if len(points) >= 3:
            break

    if points:
        body = "\n".join(f"• {p}" for p in points)
    elif had_artifact:
        body = "• AI 근거 문장 오염 감지로 상세 근거는 전송하지 않았습니다."
    else:
        body = "• 핵심 근거 요약 생성 실패"
    return f"{verdict}\n{body}"


def _compact_swing_reject_reason(raw_reason: str) -> str:
    """15시 AI 보류 사유 압축. 내부 지시문 누출 줄은 제거한다."""
    had_artifact = _has_model_artifact_text(raw_reason)
    text = _strip_prompt_leak_lines(raw_reason)
    if not text:
        return "AI 보류 사유 오염 감지: 상세 원문은 전송하지 않았습니다." if had_artifact else "AI 보류 사유 요약 생성 실패"
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "AI 보류 사유 요약 생성 실패"
    head = _short_complete_dm_line(
        lines[0],
        max_chars=120,
        fallback="오버나이트 진입 판단: 보류",
    )
    points: list[str] = []
    for ln in lines[1:]:
        clean = _compact_point_from_line(ln)
        if not clean:
            continue
        points.append(clean)
        if len(points) >= 3:
            break
    if points:
        body = "\n".join(f"• {p}" for p in points)
    elif had_artifact:
        body = "• AI 보류 사유 오염 감지: 상세 원문은 전송하지 않았습니다."
    else:
        body = "• 상세 사유 없음"
    return f"{head}\n{body}"


async def job_morning_review(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 07:00 — 아침 뉴스 요약
    밤새(어제 15:00 이후) 텔레그램 채널에서 수집된 뉴스를 AI 요약 후 전송.
    raw 뉴스 전송 없음 — 요약본만.
    ※ 백테스트/피드백은 12:00 job으로 분리됨.
    """
    if not is_market_day(datetime.now(tz=_KST)):
        logger.info("휴장일 — job_morning_review skip")
        return
    logger.info("[로컬] job_morning_review 시작")
    try:
        if not await _run_sync(send_message_ok, "🌅 아침 브리핑"):
            logger.error("🌅 아침 브리핑 미전달 — job_state 미기록(이후 catch-up에서 재시도)")
            return

        from news.news_db import get_news_since

        now = datetime.now(tz=_KST)
        is_monday = now.weekday() == 0

        if is_monday:
            # 월요일: 금요일 15:00 이후 ~ 지금 (주말 동안 쌓인 것)
            news = await _run_sync(get_news_since, 3, 200, 15)
            news_label = "주말 뉴스 요약 (금~일)"
        else:
            # 화~금: 어제 15:00 이후 ~ 지금 (약 16시간)
            news = await _run_sync(get_news_since, 1, 100, 15)
            news_label = "밤새 뉴스 요약"

        if news:
            texts = [f"[{n.get('source','')}] {n['title']}" for n in news if n.get("title")]
            if texts:
                summary = await _run_sync(summarize_catchup, texts)
                if summary:
                    if not await _send_with_plain_fallback(
                        f"📰 <b>[{news_label}]</b> {len(texts)}건\n\n{summary}",
                        label="07:00 morning news",
                    ):
                        logger.error("아침 뉴스 본문 미전달 — job_state 미기록")
                        return
                else:
                    from telegram_bot.sender import send_error_alert
                    await _run_sync(send_error_alert, "아침 뉴스 AI 요약 실패",
                                    Exception("summarize_catchup 반환값 없음"))
                    return

                # 전날 추천 종목이 뉴스에 언급되었는지 체크
                try:
                    from stock.backtest import get_recommendations_by_date
                    yesterday = (datetime.now(tz=_KST) - timedelta(days=1)).date()
                    recs = await _run_sync(get_recommendations_by_date, yesterday)
                    if recs:
                        matched = []
                        for r in recs:
                            name = r["name"]
                            theme = r["theme"]
                            for t in texts:
                                if name in t or (theme and theme in t):
                                    tag = r.get("market_tag", "[KRX]")
                                    matched.append(f"• {tag} {name}" + (f" (테마: {theme})" if theme else ""))
                                    break
                        if matched:
                            if not await _run_sync(
                                send_message_ok,
                                f"🔔 <b>[전날 추천 종목 뉴스 언급]</b>\n" + "\n".join(matched),
                            ):
                                logger.error("추천 언급 안내 미전달 — job_state 미기록")
                                return
                except Exception:
                    pass
            else:
                if not await _run_sync(
                    send_message_ok,
                    "📰 <b>[아침 뉴스]</b> 수집된 뉴스 없음\n"
                    "채널 리더(channel_reader.py)가 실행 중인지 확인 필요",
                ):
                    logger.error("뉴스 없음 안내 미전달 — job_state 미기록")
                    return
        else:
            if not await _run_sync(
                send_message_ok,
                "📰 <b>[아침 뉴스]</b> 수집된 뉴스 없음\n"
                "채널 리더(channel_reader.py)가 실행 중인지 확인 필요",
            ):
                logger.error("뉴스 없음 안내 미전달 — job_state 미기록")
                return

        _record_job_run("job_morning_review")
    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "07:00 아침 뉴스 요약 오류", e, traceback.format_exc()[-600:])


async def job_noon_feedback(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 12:00 — 어제 추천 피드백
    어제 15:00에 추천한 종목이 오늘 장에서 어떻게 됐는지 분석.
    ※ 월요일은 금요일 추천 기준 (주말 이틀 건너뜀)
    """
    if not is_market_day(datetime.now(tz=_KST)):
        logger.info("휴장일 — job_noon_feedback skip")
        return
    logger.info("[로컬] job_noon_feedback 시작")
    try:
        from stock.backtest import (
            build_feedback_stock_detail_reports,
            build_feedback_summary_report,
            diagnose_noon_feedback_empty,
            evaluate_pending_for_rec_date,
            get_evaluated_feedback_results_for_rec_date,
            previous_recommendation_market_day,
        )
        from stock.toss_order_tracker import mark_auto_trace_failures_for_rec_date

        now = datetime.now(tz=_KST)
        rec_date = previous_recommendation_market_day(now.date()).isoformat()
        day_label = f"직전 추천 거래일 {rec_date}"

        if not await _send_with_plain_fallback(
            f"📋 <b>[12:00 피드백]</b> {day_label} 추천 종목 결과 분석 중..."
        ):
            logger.error("12:00 시작 DM 전송 실패 — job_state 미기록")
            return

        await _run_sync(mark_auto_trace_failures_for_rec_date, rec_date)
        results = await _run_sync(evaluate_pending_for_rec_date, rec_date)
        try:
            from stock.v3_shadow_tracker import (
                build_v3_shadow_comparison,
                evaluate_pending_v3_shadow_days,
            )

            shadow_updated = await _run_sync(evaluate_pending_v3_shadow_days)
            shadow_compare = await _run_sync(build_v3_shadow_comparison)
            logger.info(
                "V3 shadow first-price evaluation: updated=%d recorded=%d ready=%s common=%s",
                shadow_updated,
                int(shadow_compare.get("recorded_days") or 0),
                bool(shadow_compare.get("ready_for_decision")),
                shadow_compare.get("common_days") or {},
            )
        except Exception as _shadow_e:
            logger.warning("V3 shadow 정오 평가 실패 (기존 피드백 계속): %s", _shadow_e)
        if not results:
            results = await _run_sync(get_evaluated_feedback_results_for_rec_date, rec_date)
        if not results:
            detail = await _run_sync(diagnose_noon_feedback_empty, None, rec_date)
            if not await _send_with_plain_fallback(detail, label="12:00 empty feedback"):
                logger.error("12:00 빈 결과 안내 DM 전송 실패 — job_state 미기록")
                return
            _record_job_run("job_noon_feedback")
            return

        # 종목별 상세 피드백 (복사/재학습용)
        try:
            detail_reports = await _run_sync(build_feedback_stock_detail_reports, results)
            if detail_reports:
                for detail_report in detail_reports:
                    if not await _send_with_plain_fallback(detail_report, label="12:00 stock detail feedback"):
                        logger.error("12:00 종목별 상세 피드백 DM 전송 실패 — job_state 미기록")
                        return
            else:
                logger.error("12:00 종목별 상세 피드백이 비어 있음 — job_state 미기록")
                return
            summary_report = await _run_sync(build_feedback_summary_report, results)
            if summary_report:
                if not await _send_with_plain_fallback(summary_report, label="12:00 summary feedback"):
                    logger.error("12:00 종목별 상세 피드백 DM 전송 실패 — job_state 미기록")
                    return
            else:
                logger.error("12:00 요약 피드백이 비어 있음 — job_state 미기록")
                return
        except Exception as _de:
            logger.error("정오 상세 피드백 생성 실패 — job_state 미기록: %s", _de)
            return

        _record_job_run("job_noon_feedback")

    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "12:00 피드백 오류", e, traceback.format_exc()[-600:])


async def resend_noon_feedback_for_rec_date(
    rec_date_iso: str,
    *,
    include_extras: bool = True,
    intro_prefix: str = "🔄 <b>[12:00 피드백 재전송]</b>",
) -> bool:
    """
    이미 평가된 추천일(rec_date)을 새 12시 포맷으로 다시 보낸다.
    순서: 시작 메시지 1개 → 종목별 메시지 → 마지막 요약.
    """
    from stock.backtest import (
        build_feedback_stock_detail_reports,
        build_feedback_summary_report,
        diagnose_noon_feedback_empty,
        evaluate_pending_for_rec_date,
        get_evaluated_feedback_results_for_rec_date,
        reprice_evaluated_recommendations,
    )
    from stock.toss_order_tracker import mark_auto_trace_failures_for_rec_date

    label = f"추천일 {rec_date_iso}"
    ok_all = True
    if not await _send_with_plain_fallback(
        f"{intro_prefix} {label} 기준 새 피드백 형식으로 다시 보냅니다.",
        label="12:00 resend intro",
    ):
        return False

    await _run_sync(mark_auto_trace_failures_for_rec_date, rec_date_iso)
    await _run_sync(evaluate_pending_for_rec_date, rec_date_iso)
    await _run_sync(reprice_evaluated_recommendations, None, rec_date_iso)
    results = await _run_sync(get_evaluated_feedback_results_for_rec_date, rec_date_iso)
    if not results:
        detail = await _run_sync(diagnose_noon_feedback_empty, None, rec_date_iso)
        return await _send_with_plain_fallback(
            detail,
            label="12:00 resend empty",
        )

    try:
        detail_reports = await _run_sync(build_feedback_stock_detail_reports, results)
        for detail_report in detail_reports:
            ok_all = bool(await _send_with_plain_fallback(detail_report, label="12:00 resend stock detail")) and ok_all
        summary_report = await _run_sync(build_feedback_summary_report, results)
        if summary_report:
            ok_all = bool(await _send_with_plain_fallback(summary_report, label="12:00 resend summary")) and ok_all
        else:
            ok_all = False
    except Exception as _de:
        logger.warning("정오 새 포맷 재전송 실패: %s", _de)
        ok_all = False

    return ok_all


async def job_news_digest(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 14:50 — 뉴스 다이제스트 내부 빌드 (메시지 전송 없음).
    15:00 스크리너의 뉴스 감성 분석(호재/악재)에 활용됨.
    """
    if not is_market_day(datetime.now(tz=_KST)):
        logger.info("휴장일 — job_news_digest skip")
        return
    logger.info("[로컬] job_news_digest 시작")
    try:
        from news.digest import build_daily_digest
        await _run_sync(build_daily_digest)
        logger.info("뉴스 다이제스트 빌드 완료 (15:00 스크리너에서 활용)")
    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "14:50 뉴스 다이제스트 빌드 오류", e, traceback.format_exc()[-400:])
    finally:
        _record_job_run("job_news_digest")


async def job_swing_recommendation(context: ContextTypes.DEFAULT_TYPE):
    """
    매일 15:00 — 오버나이트 스윙 종목 추천.

    흐름:
      1. 뉴스 다이제스트 확인 (14:50에 생성됨)
      2. 핀업 → 오늘 상승 테마 목록 수집
      3. 테마 구성 종목 수집
      4. 거래대금/거래량/체결강도/수급/뉴스로 스크리닝
      5. AI 분석 → 종목별 단기 매매 리포트
      6. 텔레그램 전송
    """
    if not is_market_day(datetime.now(tz=_KST)):
        logger.info("휴장일 — job_swing_recommendation skip")
        return
    global _swing_reco_running
    if _swing_reco_running:
        logger.warning("job_swing_recommendation 중복 실행 감지 — 이번 호출은 건너뜀")
        return
    _swing_reco_running = True
    job_started = _time_module.monotonic()
    logger.info("[로컬] job_swing_recommendation 시작")
    loop = asyncio.get_event_loop()
    recommend_anchor_kst = datetime.now(tz=_KST).replace(hour=15, minute=0, second=0, microsecond=0)
    rec_date_iso = recommend_anchor_kst.date().isoformat()
    swing_dm_state: dict[str, float] = {}

    async def _begin_15m_dm(label: str = "15:00 swing message") -> float:
        return await _wait_before_swing_dm_build(label=label, state=swing_dm_state)

    async def _send_15m_dm_after_build(
        text: str,
        *,
        label: str = "15:00 swing message",
        started_at: float,
    ) -> bool:
        await _wait_until_swing_dm_build_window_elapsed(started_at, label=label)
        return await _send_with_plain_fallback(text, label=label)

    async def _send_15m_dm(text: str, *, label: str = "15:00 swing message") -> bool:
        return await _send_swing_dm_with_gap(text, label=label, state=swing_dm_state)

    await _send_15m_dm(
        "⏳ <b>[15:00 오버나이트 추천]</b> 오늘 테마 분석 중...",
        label="15:00 swing start",
    )

    try:
        # 초기 운영에서 과민 경고를 줄이기 위해 임계치를 완화.
        DIGEST_EMPTY_ISSUES_ALERT_THRESHOLD = 0.15
        NEWS_ISSUES_NONEMPTY_ALERT_THRESHOLD = 0.10
        NEWS_STALE_ALERT_SEC = 30 * 60

        # 1. 테마 목록 + 구성 종목 수집
        from stock.theme_mapper import get_broad_swing_candidates, get_rising_themes
        from news.digest import get_digest_metrics
        themes = await loop.run_in_executor(
            None, lambda: get_rising_themes(min_diff=3.0, limit=5)
        )
        candidates = await loop.run_in_executor(
            None, lambda: get_broad_swing_candidates(top_themes=5, min_theme_diff=3.0, themes=themes)
        )

        if not candidates:
            try:
                from stock.v3_shadow_tracker import record_v3_shadow_data_unavailable

                await _run_sync(
                    partial(
                        record_v3_shadow_data_unavailable,
                        rec_date_iso,
                        reason="15:00 후보 수집 결과 0건",
                    )
                )
            except Exception as _shadow_e:
                logger.warning("V3 shadow 데이터 없음 기록 실패: %s", _shadow_e)
            if not themes:
                _alert = (
                    "⚠️ <b>[15:00 오버나이트 추천]</b> 오늘 상승 테마를 찾지 못했어요.\n"
                    "· 키움 테마 API·네이버 폴백 모두 0건 (장세가 매우 약하거나 연결 문제)\n"
                    "· sori.log 에서 <code>theme_mapper</code> 줄을 확인해 주세요."
                )
            else:
                names = ", ".join(
                    str(t.get("keyword") or "") for t in themes[:5] if t.get("keyword")
                )
                _alert = (
                    "⚠️ <b>[15:00 오버나이트 추천]</b> 테마는 잡혔지만 구성 종목을 못 가져왔어요.\n"
                    f"· 테마 {len(themes)}개: {names or '(이름 없음)'}\n"
                    "· 키움 ka90002(테마 구성종목) 또는 네이버 폴백 실패 — sori.log 확인"
                )
            await _send_15m_dm(_alert, label="15:00 no theme alert")
            return

        # 2. 오늘 상승 테마 뉴스를 먼저 수집하고 digest를 재생성해야
        #    15:00 스크리너의 news_issues 반영률이 실제에 가깝게 나온다.
        try:
            from news.theme_news import collect_news_for_theme
            from news.digest import build_daily_digest
            counts = []
            # 네이버 차단(403/429) 완화를 위해 동시 호출 대신 순차 수집
            for t in themes:
                kw = t.get("keyword", "")
                if not kw:
                    continue
                c = await loop.run_in_executor(None, lambda k=kw: collect_news_for_theme(k, limit=8))
                counts.append(c)
                await asyncio.sleep(0.35)
            total_theme_news = sum(c for c in counts if isinstance(c, int))
            logger.info("테마 뉴스 수집 완료: %d건 → news_db", total_theme_news)
            await loop.run_in_executor(None, build_daily_digest)
        except Exception as _te:
            _ops_inc("theme_news_collect_fail")
            logger.warning("테마 뉴스 수집/리빌드 실패 (계속 진행): %s", _te)

        try:
            dm = await loop.run_in_executor(None, get_digest_metrics)
            schema_mismatch = int(dm.get("schema_mismatch_count", 0) or 0)
            if schema_mismatch > 0:
                _ops_inc("digest_schema_mismatch", schema_mismatch)
                await _run_sync(
                    send_status_alert,
                    "digest_schema_mismatch",
                    (
                        f"🧩 <b>[digest 스키마 경고]</b>\n"
                        f"- 불일치 항목: {schema_mismatch}건\n"
                        f"- digest 종목: {int(dm.get('digest_stock_count', 0) or 0)}건"
                    ),
                )
            issues_ratio = float(dm.get("issues_nonempty_ratio", 0.0) or 0.0)
            if issues_ratio < DIGEST_EMPTY_ISSUES_ALERT_THRESHOLD:
                _ops_inc("digest_empty_issues_alert")
                await _run_sync(
                    send_status_alert,
                    "digest_empty_issues_ratio",
                    (
                        f"🧪 <b>[digest 품질 저하]</b>\n"
                        f"- issues 비어있지 않은 비율: {issues_ratio:.1%}\n"
                        f"- 임계치: {DIGEST_EMPTY_ISSUES_ALERT_THRESHOLD:.0%}"
                    ),
                )
        except Exception as _dm_e:
            logger.warning("digest 메트릭 가드 실패 (계속 진행): %s", _dm_e)

        # 3. 스크리닝 (메인 + 위험 2-way)
        from stock.screener import screen_stocks
        screen_started = _time_module.monotonic()
        buckets = await loop.run_in_executor(
            None,
            lambda: screen_stocks(
                candidates,
                bucket_mode="mixed_v2",
                include_v3_shadow=True,
            ),
        )
        logger.info("15:00 스크리닝 완료: %.2f초", _time_module.monotonic() - screen_started)

        main_stocks    = buckets.get("main", [])
        risk_stocks    = buckets.get("risk", [])
        filtered_out   = buckets.get("filtered_out", [])
        filter_audit   = dict(buckets.get("filter_audit") or {})
        v3_shadow_variants = dict(buckets.get("v3_shadow_variants") or {})

        # 버킷 내부 중복 종목 제거 (동일 코드 중복 분석 방지)
        main_stocks = _dedupe_stocks_by_code(main_stocks)
        risk_stocks = _dedupe_stocks_by_code(risk_stocks)
        filter_audit["post_dedupe_candidate_counts"] = {
            "main": len(main_stocks),
            "risk": len(risk_stocks),
            "total": len(main_stocks) + len(risk_stocks),
        }

        try:
            from stock.v3_shadow_tracker import record_v3_shadow_screen

            await _run_sync(
                partial(
                    record_v3_shadow_screen,
                    rec_date_iso,
                    v2_screened=main_stocks + risk_stocks,
                    v3_variants=v3_shadow_variants,
                )
            )
            logger.info(
                "V3 shadow 무발송 기록 완료: variants=%s v2=%d",
                sorted(v3_shadow_variants),
                len(main_stocks) + len(risk_stocks),
            )
        except Exception as _shadow_e:
            logger.warning("V3 shadow 스크린 기록 실패 (V2 발송 계속): %s", _shadow_e)

        try:
            from stock.theme_diversify import concentration_stats
            _pre = concentration_stats(main_stocks + risk_stocks)
            logger.info(
                "15:00 추천 테마 분산(스크리너 후): unique=%d max_share=%.0f%% theme=%s",
                _pre.get("unique_themes", 0),
                float(_pre.get("max_theme_share", 0) or 0) * 100,
                _pre.get("max_theme", ""),
            )
        except Exception:
            pass

        try:
            approved = list(main_stocks) + list(risk_stocks)
            if approved:
                nonempty = 0
                for s in approved:
                    issues = s.get("news_issues", [])
                    if isinstance(issues, list) and len(issues) > 0:
                        nonempty += 1
                ratio = nonempty / len(approved)
                if len(approved) >= 3 and ratio < NEWS_ISSUES_NONEMPTY_ALERT_THRESHOLD:
                    _ops_inc("news_reflection_alert")
                    await _run_sync(
                        send_status_alert,
                        "news_reflection_low",
                        (
                            f"🧭 <b>[뉴스 반영률 경고]</b>\n"
                            f"- 승인 후보 뉴스 반영률: {ratio:.1%} ({nonempty}/{len(approved)})\n"
                            f"- 임계치: {NEWS_ISSUES_NONEMPTY_ALERT_THRESHOLD:.0%}"
                        ),
                    )
        except Exception as _nr_e:
            logger.warning("뉴스 반영률 가드 실패 (계속 진행): %s", _nr_e)

        if not main_stocks and not risk_stocks:
            from stock.filter_audit import attach_delivery_result, format_filter_audit_message

            filter_summary = ""
            if filtered_out:
                filter_summary = "\n\n<b>필터링 사유:</b>\n" + "\n".join(
                    f"  ✗ {f['name']}: {f['reason']}" for f in filtered_out[:10]
                )
            await _send_15m_dm(
                f"⚠️ 오늘은 추천 후보가 없어요.\n"
                f"(2-way 최적화 기준으로 메인/위험 후보를 찾지 못했습니다)"
                f"{filter_summary}",
                label="15:00 no screened candidates",
            )
            db_date_count = 0
            try:
                from stock.backtest import get_recommendations_by_date

                db_date_count = await _run_sync(
                    lambda: len(get_recommendations_by_date(datetime.now(tz=_KST).date()))
                )
            except Exception as _db_e:
                logger.warning("추천 DB 저장 확인 실패: %s", _db_e)
            filter_audit = attach_delivery_result(
                filter_audit,
                approved_main=0,
                approved_risk=0,
                ai_candidate_count=0,
                held_count=0,
                json_count=0,
                db_record_ok_count=0,
                db_date_count=db_date_count,
            )
            await _run_sync(_save_today_filter_audit, filter_audit, datetime.now(tz=_KST))
            await _send_15m_dm(
                format_filter_audit_message(filter_audit),
                label="filter audit",
            )
            return

        # 3-1. 추천 종목별 뉴스 수집 → search_news(stock_name)로 찾을 수 있게
        # 테마 뉴스만으론 종목명 검색 시 결과가 안 나오므로, 종목명으로 직접 수집
        try:
            from news.theme_news import collect_news_for_stock
            stock_counts = []
            # 종목명 뉴스도 순차 수집해 차단 가능성 감소
            for s in main_stocks + risk_stocks:
                name = s.get("name", "")
                theme = s.get("theme", "")
                if not name:
                    continue
                c = await loop.run_in_executor(
                    None, lambda n=name, t=theme: collect_news_for_stock(n, t, limit=5)
                )
                stock_counts.append(c)
                await asyncio.sleep(0.25)
            logger.info("종목별 뉴스 수집 완료: %d건 → news_db", sum(c for c in stock_counts if isinstance(c, int)))
        except Exception as _e:
            _ops_inc("stock_news_collect_fail")
            logger.warning("종목별 뉴스 수집 실패 (계속 진행): %s", _e)

        try:
            latest_age = await loop.run_in_executor(None, _get_latest_news_age_sec)
            if latest_age is not None and latest_age > NEWS_STALE_ALERT_SEC:
                _ops_inc("news_stale_alert")
                await _run_sync(
                    send_status_alert,
                    "news_stale_guard",
                    (
                        f"⏱️ <b>[뉴스 신선도 경고]</b>\n"
                        f"- 최신 뉴스 경과: {latest_age // 60}분\n"
                        f"- 임계치: {NEWS_STALE_ALERT_SEC // 60}분"
                    ),
                )
        except Exception as _age_e:
            logger.warning("뉴스 신선도 가드 실패 (계속 진행): %s", _age_e)

        # 4. 오늘 상승 테마 요약 헤더
        theme_summary = "\n".join(
            f"  #{t['rank']} {t['keyword']} <b>{t['diff']:+.1f}%</b>"
            for t in themes
        )

        header = (
            f"📊 <b>[오버나이트 추천] {_get_today_str()}</b>\n\n"
            f"🔥 오늘 상승 테마\n{theme_summary}\n\n"
            f"─────────────────────\n"
            f"추천 시각 현재가(실시간 스냅샷) 기준 진입 → 내일 <b>08:00 프장</b> 또는 <b>09:00 본장</b> 급등 시 매도\n\n"
            f"📌 메인 {len(main_stocks)}종목"
            + (f" + ⚠️ 위험 {len(risk_stocks)}종목" if risk_stocks else "")
        )
        if not await _send_15m_dm(header, label="15:00 swing header"):
            logger.error("15:00 추천 헤더 전송 실패")

        # 5. 종목별 AI 리포트 + "보류/위험" 판정 시 제거
        from stock.analyzer import analyze_swing
        from news.news_db import search_company_news, search_news
        from stock.backtest import record_held_candidate, record_recommendation
        _analysis_cache: dict[str, str] = {}
        held_reports: list[dict] = []

        async def _analyze_and_dispatch(
            stock,
            label_prefix,
            is_risk: bool = False,
            dispatch: Callable[[str], asyncio.Future] | None = None,
        ):
            """AI 리포트 생성 + 보류 판정 체크 + 분배. 승인되면 True 반환."""
            from telegram_bot.sender import send_error_alert
            stock_name = stock.get("name", "?")
            stock_code = stock.get("stock_code", "")
            tagged_stock_name = f"{_market_tag(stock_name, stock_code, stock)} {stock_name}"
            build_started_at = await _begin_15m_dm(
                f"15:00 swing recommendation build {label_prefix} {stock_name}"
            )

            async def _default_dispatch(msg: str) -> bool:
                return await _send_15m_dm_after_build(
                    msg,
                    label="15:00 swing recommendation",
                    started_at=build_started_at,
                )

            dispatch = dispatch or _default_dispatch

            def _compact_report(raw_report: str) -> str:
                """
                가독성 개선: 요약 우선 전송.
                """
                return _compact_swing_report(raw_report)

            def _compact_reject_reason(raw_reason: str) -> str:
                """
                보류 사유를 짧게 요약해 메시지 잘림 방지.
                """
                return _compact_swing_reject_reason(raw_reason)

            try:
                # DM/AI/DB가 같은 숫자를 쓰도록: 당일 15:00 가격으로 고정 갱신
                from stock.data import refresh_stock_price_snapshot_for_dispatch

                await loop.run_in_executor(
                    None,
                    partial(
                        refresh_stock_price_snapshot_for_dispatch,
                        stock,
                        lock_dt=recommend_anchor_kst,
                    ),
                )
                # 종목명 + 테마명 동시 검색 → 관련 뉴스 풍부하게 수집
                theme_name = stock.get("theme", "")
                news_by_stock = await loop.run_in_executor(
                    None,
                    lambda c=stock.get("stock_code", ""), n=stock_name: search_company_news(
                        c, n, limit=4
                    ),
                )
                news_by_theme = await loop.run_in_executor(
                    None, lambda t=theme_name: search_news(t, limit=3)
                ) if theme_name else []
                # 중복 제거 후 합산
                seen = set()
                news_snippets = []
                for s in news_by_stock + news_by_theme:
                    key = s[:40]
                    if key not in seen:
                        seen.add(key)
                        news_snippets.append(s)
                news_snippets = news_snippets[:6]

                snapshot = str(stock.get("snapshot_ts", ""))
                dedupe_key = f"{stock.get('stock_code','')}|{snapshot}|{'||'.join(news_snippets)}"
                report = _analysis_cache.get(dedupe_key)
                if report is None:
                    report = await analyze_swing(stock, news_snippets)
                    _analysis_cache[dedupe_key] = report or ""

                if not report:
                    await dispatch(
                        f"⚠️ <b>{label_prefix} {html.escape(tagged_stock_name, quote=False)}</b> — AI 분석 결과 없음 (API 오류 가능)"
                    )
                    return False
                # analyze_swing이 실패 문자열(❌ ...)을 반환하는 경우, 성공 리포트로 처리하지 않는다.
                if report.strip().startswith("❌"):
                    await dispatch(f"{label_prefix}\n{report}")
                    return False

                # AI 판정 결과는 첫 줄의 "오버나이트 진입 판단" 결론만 신뢰한다.
                # 본문 리스크 설명의 "위험" 단어만으로 매수 적합 종목을 탈락시키지 않는다.
                report_for_ai = _swing_ai_body_for_verdict(report)
                if (
                    _has_model_artifact_text(report_for_ai or report)
                    or has_prompt_draft_artifacts(report_for_ai or report)
                ):
                    compact_reason = "AI 응답 오염 감지: 내부 작성 메모나 모델 찌꺼기가 섞여 추천 판정을 보류했습니다."
                    locked_price = int(stock.get("current_price") or 0)
                    if locked_price > 0:
                        stock["entry_price_locked"] = locked_price
                        stock["current_price"] = locked_price
                    held_ok = await _run_sync(record_held_candidate, stock, compact_reason)
                    if not held_ok:
                        logger.warning("AI 응답 오염 후보 DB 기록 실패: %s", tagged_stock_name)
                    held_reports.append(
                        {
                            "name": tagged_stock_name,
                            "code": _display_stock_code(stock.get("stock_code", "")),
                            "bucket": "위험" if is_risk else "메인",
                            "reason": compact_reason,
                        }
                    )
                    await dispatch(
                        f"⚠️ <b>{label_prefix} {html.escape(tagged_stock_name, quote=False)}</b> — AI 응답 오염으로 보류\n\n"
                        f"{html.escape(compact_reason, quote=False)}"
                    )
                    return False
                is_rejected = _is_swing_ai_rejected(report_for_ai or report)

                if is_rejected:
                    # 보류 이유를 정확하고 구체적으로 추출해서 전송
                    reason = _extract_reject_reason(report_for_ai or report)
                    compact_reason = _compact_reject_reason(reason)
                    locked_price = int(stock.get("current_price") or 0)
                    if locked_price > 0:
                        stock["entry_price_locked"] = locked_price
                        stock["current_price"] = locked_price
                    held_ok = await _run_sync(record_held_candidate, stock, compact_reason)
                    if not held_ok:
                        logger.warning("AI 보류 후보 DB 기록 실패: %s", tagged_stock_name)
                    held_reports.append(
                        {
                            "name": tagged_stock_name,
                            "code": _display_stock_code(stock.get("stock_code", "")),
                            "bucket": "위험" if is_risk else "메인",
                            "reason": compact_reason,
                        }
                    )
                    await dispatch(
                        f"🚫 <b>{label_prefix} {html.escape(tagged_stock_name, quote=False)}</b> — AI 판정 보류\n\n"
                        f"<b>보류 근거:</b>\n{html.escape(compact_reason, quote=False)}"
                    )
                    return False

                # 승인 직전 가격을 잠근다: DM 표기값과 DB entry_price를 동일하게 고정.
                locked_price = int(stock.get("current_price") or 0)
                if locked_price <= 0:
                    await dispatch(
                        f"⚠️ <b>{label_prefix} {html.escape(tagged_stock_name, quote=False)}</b> — 실시간 가격 잠금에 실패했습니다. "
                        "(current_price 없음) 추천을 건너뜁니다."
                    )
                    return False
                stock["entry_price_locked"] = locked_price
                stock["current_price"] = locked_price

                # 승인 → 백테스트 기록 + 리포트 전송 (DB 실패 시 승인 취소 — JSON만 있고 DB 비는 현상 방지)
                rec_ok = await _run_sync(record_recommendation, stock)
                if not rec_ok:
                    await dispatch(
                        f"⚠️ <b>{label_prefix} {html.escape(tagged_stock_name, quote=False)}</b> — 추천 DB 기록에 실패했습니다. "
                        "(진입가 없음 또는 DB 오류) 12:00 피드백에 반영되지 않을 수 있어요."
                    )
                    return False

                # 위험 또는 보완 메인은 경고 딱지를 유지해 "안전한 종목"처럼 보이지 않게 한다.
                warning_tag = ""
                caution_main = str(stock.get("main_selection_reason") or "") in {
                    "strong_score",
                    "fallback_best",
                }
                if stock.get("risk_warnings") and (is_risk or caution_main):
                    warning_label = "위험" if is_risk else "주의"
                    warning_text = " / ".join(
                        html.escape(str(x), quote=False)
                        for x in (stock.get("risk_warnings") or [])
                    )
                    warning_tag = f"\n⚠️ <b>{warning_label}:</b> {warning_text}\n"

                compact = html.escape(_compact_report(report_for_ai or report), quote=False)
                price_lock_line = f"\n🎯 <b>진입 기준가(고정):</b> {locked_price:,.0f}원\n"
                full = (
                    f"<b>{label_prefix} {html.escape(tagged_stock_name, quote=False)}</b>"
                    f" {warning_tag}{price_lock_line}{compact}"
                )
                if not await dispatch(full):
                    logger.error("15:00 승인 추천 전송 실패: %s", tagged_stock_name)
                    return False
                return True

            except Exception as e:
                import traceback
                tb = traceback.format_exc()
                await _run_sync(send_error_alert, f"AI 분석 실패 — {tagged_stock_name}", e, tb[-600:])
                return False

        approved_items: list[dict] = []

        # ── 메인 추천 (15:00 일괄) ──
        approved_main = 0
        if main_stocks:
            await _send_15m_dm(
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📈 <b>메인 추천 — 오늘 중심 후보</b>\n"
                f"(완전 안전이 아니라 오늘 추천 후보 중 우선 확인할 종목)",
                label="15:00 main section header",
            )
            for i, stock in enumerate(main_stocks, 1):
                ok = await _analyze_and_dispatch(stock, f"[메인 {i}/{len(main_stocks)}]")
                if ok:
                    approved_main += 1
                    approved_items.append(stock)

        # ── 위험 종목 (15:00 일괄) ──
        approved_risk = 0
        if risk_stocks:
            await _send_15m_dm(
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⚠️ <b>위험 — 조건부 접근</b>\n"
                f"(과열/유동성/수급/기술 조건 중 하나 이상 주의)\n"
                f"<b>소액만 접근, 수익 구간은 짧게 정리 권장</b>",
                label="15:00 risk section header",
            )
            for i, stock in enumerate(risk_stocks, 1):
                ok = await _analyze_and_dispatch(
                    stock, f"[위험 {i}/{len(risk_stocks)}]", is_risk=True
                )
                if ok:
                    approved_risk += 1
                    approved_items.append(stock)

        # 20:00 재점검/12:00 피드백용으로 15시 추천 종목 저장
        to_save_items = approved_items
        json_saved_count = 0
        if to_save_items:
            _save_today_recommendations(to_save_items)
            try:
                store = _load_daily_recommendations()
                today_key = datetime.now(tz=_KST).strftime("%Y-%m-%d")
                json_saved_count = len((store.get(today_key) or {}).get("items") or [])
            except Exception as _json_e:
                logger.warning("추천 JSON 저장 확인 실패: %s", _json_e)
                json_saved_count = len(to_save_items)

        try:
            from stock.v3_shadow_tracker import record_v3_shadow_approved

            await _run_sync(
                partial(
                    record_v3_shadow_approved,
                    rec_date_iso,
                    approved_items,
                )
            )
        except Exception as _shadow_e:
            logger.warning("V3 shadow V2 최종승인 기록 실패: %s", _shadow_e)

        total_approved = approved_main + approved_risk
        ai_candidate_count = len(main_stocks) + len(risk_stocks)
        db_date_count = total_approved
        try:
            from stock.backtest import get_recommendations_by_date

            db_date_count = await _run_sync(
                lambda: len(get_recommendations_by_date(datetime.now(tz=_KST).date()))
            )
        except Exception as _db_e:
            logger.warning("추천 DB 저장 확인 실패: %s", _db_e)
        if total_approved == 0:
            if ai_candidate_count == 0:
                no_main_msg = (
                    "⚠️ <b>메인·위험 후보가 없어</b> AI 승인 추천을 보내지 않았습니다.\n"
                    "(2-way 최적화 기준에서 추천 후보가 부족했습니다)\n"
                )
                if filtered_out:
                    top_reasons = filtered_out[:3]
                    no_main_msg += "\n<b>주요 제외 사유:</b>\n" + "\n".join(
                        f"  ✗ {f['name']}: {f['reason'][:80]}" for f in top_reasons
                    )
                no_main_msg += "\n오늘은 쉬어가는 날!"
                await _send_15m_dm(no_main_msg, label="15:00 no candidate message")
            else:
                brief_lines: list[str] = []
                for i, h in enumerate(held_reports[:4], 1):
                    reason_lines = [ln.strip() for ln in str(h.get("reason") or "").splitlines() if ln.strip()]
                    reason_head = reason_lines[0] if reason_lines else "보류 사유 요약 없음"
                    reason_head = _short_complete_dm_line(
                        reason_head,
                        max_chars=72,
                        fallback="보류 사유는 상세 문장이 길어 요약에서 제외했습니다.",
                    )
                    detail_points: list[str] = []
                    for ln in reason_lines[1:]:
                        t = re.sub(r"\s+", " ", ln.lstrip("-• ").strip())
                        if not t:
                            continue
                        t = _short_complete_dm_line(
                            t,
                            max_chars=68,
                            fallback="세부 근거는 상세 문장이 길어 요약에서 제외했습니다.",
                        )
                        detail_points.append(f"   - {t}")
                        if len(detail_points) >= 2:
                            break
                    if not detail_points:
                        detail_points = ["   - 세부 근거: 변동성/수급/오버나이트 적합성 점검에서 보수 판정"]
                    brief_lines.append(
                        f"{i}) [{h.get('bucket','?')}] <b>{h.get('name','?')}({h.get('code','')})</b>\n"
                        f"   - 요약: {reason_head}\n"
                        + "\n".join(detail_points)
                    )
                hold_report = (
                    "\n\n🧾 <b>AI 보류 요약 보고서</b>\n"
                    f"- 검토: {ai_candidate_count}종목\n"
                    f"- 보류: {len(held_reports)}종목\n"
                    + ("\n".join(brief_lines) if brief_lines else "1) 보류 상세 사유 수집 실패")
                    + "\n\n※ 공통적으로 리스크/변동성/오버나이트 적합성 기준 미충족으로 판단되었습니다."
                )
                await _send_15m_dm(
                    "⚠️ 스크리너 통과 종목이 있었으나 AI 분석 결과 모두 보류 판정되었습니다.\n"
                    "오늘은 쉬어가는 날!"
                    + hold_report,
                    label="15:00 all held message",
                )
        else:
            theme_div_block = ""
            try:
                from stock.theme_diversify import format_theme_pick_summary
                if approved_items:
                    theme_div_block = "\n\n" + format_theme_pick_summary(
                        approved_items, bucket_label="최종 승인"
                    )
            except Exception:
                pass
            seed_lines = []
            allocation_map = _seed_allocation_map(approved_items)
            if approved_items:
                seed_lines.append("\n\n💰 <b>시드 100% 배분</b>")
                seed_lines.append("추천된 종목끼리 현금 비중 없이 전부 배분합니다.")
                for item in approved_items:
                    code = _display_stock_code(item.get("stock_code"))
                    name = html.escape(str(item.get("name") or code), quote=False)
                    row = allocation_map.get(code) or {}
                    profile = row.get("profile") or _exit_liquidity_profile(item)
                    seed_lines.append(
                        f"- {name}({html.escape(code, quote=False)}): {_fmt_seed_pct(row.get('pct'))} "
                        f"/ 매도 난이도 {profile['grade']}({profile['label']})"
                    )
            seed_block = "\n".join(seed_lines)
            await _send_15m_dm(
                f"✅ <b>추천 완료 (메인 {approved_main} + 위험 {approved_risk})</b>"
                f"{theme_div_block}{seed_block}\n\n"
                "📌 <b>매매 원칙 리마인드</b>\n"
                "1. 진입 전 <b>-5% 손절 조건주문</b> 반드시 설정\n"
                "2. 2종목 이상 추천일은 한 종목 쏠림을 피하고 <b>시드 배분표</b>를 우선 적용\n"
                "3. 매도는 <b>최대 보유수량 20% 단위</b> 분할매도\n"
                "4. 위험/저유동성 종목은 비중보다 <b>체결 가능성</b>을 먼저 보고 수익 구간 짧게 정리\n"
                "5. 같은 테마에 몰리면 <b>테마당 1~2종목</b>만 실매수 권장",
                label="15:00 completion message",
            )
            logger.info(
                "15:00 추천 완료: 승인=%d, 전체 소요 %.2f초",
                total_approved,
                _time_module.monotonic() - job_started,
            )

        try:
            from stock.filter_audit import attach_delivery_result, format_filter_audit_message

            filter_audit = attach_delivery_result(
                filter_audit,
                approved_main=approved_main,
                approved_risk=approved_risk,
                ai_candidate_count=ai_candidate_count,
                held_count=len(held_reports),
                json_count=json_saved_count,
                db_record_ok_count=total_approved,
                db_date_count=db_date_count,
            )
            await _run_sync(_save_today_filter_audit, filter_audit, datetime.now(tz=_KST))
            await _send_15m_dm(
                format_filter_audit_message(filter_audit),
                label="filter audit",
            )
        except Exception as _audit_e:
            logger.warning("필터 감사 리포트 저장/전송 실패: %s", _audit_e)

    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "15:00 오버나이트 추천 오류", e, traceback.format_exc()[-600:])
    finally:
        _swing_reco_running = False
        _record_job_run("job_swing_recommendation")


def _parse_at_to_kst(at: str) -> datetime | None:
    if not at:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(str(at), fmt)
            # news_db의 collected_at은 UTC naive 문자열이므로 UTC로 간주 후 KST 변환.
            dt_utc = pytz.UTC.localize(dt)
            return dt_utc.astimezone(_KST)
        except Exception:
            continue
    return None


def _get_latest_news_age_sec(limit: int = 1) -> int | None:
    """news_db 최신 뉴스 시각 기준 경과 초(없으면 None)."""
    from news.news_db import get_recent_news

    rows = get_recent_news(limit=max(1, limit))
    if not rows:
        return None
    at = str(rows[0].get("at", ""))
    dt = _parse_at_to_kst(at)
    if not dt:
        return None
    now = datetime.now(tz=_KST)
    age = int((now - dt).total_seconds())
    return max(0, age)


def _fmt_money(value, *, decimals: int = 0, fallback: str = "미확인") -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return fallback
    if v <= 0:
        return fallback
    if decimals:
        return f"{v:,.{decimals}f}원"
    return f"{v:,.0f}원"


def _fmt_pct(value, *, fallback: str = "미확인") -> str:
    try:
        return f"{float(value):+.2f}%"
    except (TypeError, ValueError):
        return fallback


def _fmt_qty(value, *, fallback: str = "미확인") -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return fallback
    if v <= 0:
        return fallback
    if v.is_integer():
        return f"{int(v):,}주"
    return f"{v:,.2f}주"


def _optional_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_kst_datetime(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return _KST.localize(datetime.strptime(text, fmt))
        except Exception:
            pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = _KST.localize(dt)
    return dt.astimezone(_KST)


def _recommend_anchor_dt(item: dict, rec_date_iso: str) -> datetime:
    dt = _parse_kst_datetime(item.get("snapshot_ts"))
    if dt:
        return dt
    try:
        base = datetime.fromisoformat(str(rec_date_iso)[:10])
    except Exception:
        base = datetime.now(tz=_KST)
    return _KST.localize(base.replace(hour=15, minute=0, second=0, microsecond=0))


def _daily_metrics_from_candles(rows: list[dict]) -> dict:
    clean = []
    for row in rows or []:
        close = _optional_float(row.get("close"))
        high = _optional_float(row.get("high"))
        low = _optional_float(row.get("low"))
        open_ = _optional_float(row.get("open"))
        volume = _optional_float(row.get("volume")) or 0.0
        if close is None or high is None or low is None or open_ is None:
            continue
        clean.append({"time": row.get("time"), "open": open_, "high": high, "low": low, "close": close, "volume": volume})
    if not clean:
        return {}
    last = clean[-1]
    prev = clean[-2] if len(clean) >= 2 else {}
    prior = clean[:-1]

    def _avg(values: list[float]) -> float | None:
        return sum(values) / len(values) if values else None

    closes = [float(x["close"]) for x in clean]
    ma5 = _avg(closes[-5:]) if len(closes) >= 5 else None
    ma20 = _avg(closes[-20:]) if len(closes) >= 20 else None
    ma60 = _avg(closes[-60:]) if len(closes) >= 60 else None
    avg5_vol = _avg([float(x["volume"]) for x in prior[-5:]])
    avg20_vol = _avg([float(x["volume"]) for x in prior[-20:]])
    high20 = max(float(x["high"]) for x in clean[-20:]) if clean else None
    low20 = min(float(x["low"]) for x in clean[-20:]) if clean else None
    day_range = last["high"] - last["low"]
    close_pos = ((last["close"] - last["low"]) / day_range * 100.0) if day_range > 0 else None
    prev_close = _optional_float(prev.get("close"))
    day_change = ((last["close"] - prev_close) / prev_close * 100.0) if prev_close and prev_close > 0 else None
    return {
        "last": last,
        "prev": prev,
        "ma5": ma5,
        "ma20": ma20,
        "ma60": ma60,
        "volume_ratio5": (last["volume"] / avg5_vol) if avg5_vol and avg5_vol > 0 else None,
        "volume_ratio20": (last["volume"] / avg20_vol) if avg20_vol and avg20_vol > 0 else None,
        "high20": high20,
        "low20": low20,
        "close_position_pct": close_pos,
        "day_change_pct": day_change,
        "upper_wick_pct": ((last["high"] - last["close"]) / last["close"] * 100.0) if last["close"] > 0 else None,
        "lower_wick_pct": ((min(last["open"], last["close"]) - last["low"]) / last["close"] * 100.0) if last["close"] > 0 else None,
    }


def _minute_window_summary(rows: list[dict], start_hhmm: str, end_hhmm: str) -> dict:
    start_i = int(start_hhmm.replace(":", ""))
    end_i = int(end_hhmm.replace(":", ""))
    win = []
    for row in rows or []:
        dt = _parse_kst_datetime(row.get("time"))
        if not dt:
            continue
        hhmm_i = dt.hour * 100 + dt.minute
        if start_i <= hhmm_i <= end_i:
            high = _optional_float(row.get("high"))
            low = _optional_float(row.get("low"))
            close = _optional_float(row.get("close"))
            volume = _optional_float(row.get("volume")) or 0.0
            if high is None or low is None or close is None:
                continue
            win.append({"time": dt.strftime("%H:%M"), "high": high, "low": low, "close": close, "volume": volume})
    if not win:
        return {}
    high_row = max(win, key=lambda x: x["high"])
    return {
        "start": start_hhmm,
        "end": end_hhmm,
        "high": high_row["high"],
        "high_time": high_row["time"],
        "low": min(x["low"] for x in win),
        "close": win[-1]["close"],
        "volume": sum(x["volume"] for x in win),
    }


def _buy_snapshot_from_orders(orders: list[dict], *, anchor_dt: datetime | None = None) -> dict:
    selected = []
    for order in orders or []:
        if str(order.get("side") or "").upper() != "BUY":
            continue
        execution = order.get("execution") or {}
        qty = _optional_float(execution.get("filledQuantity"))
        avg = _optional_float(execution.get("averageFilledPrice"))
        if not qty or qty <= 0 or not avg or avg <= 0:
            continue
        filled_at = _parse_kst_datetime(execution.get("filledAt") or order.get("filledAt") or order.get("orderedAt"))
        if anchor_dt and filled_at and filled_at < anchor_dt:
            continue
        amount = _optional_float(execution.get("filledAmount")) or (qty * avg)
        selected.append({"qty": qty, "avg": avg, "amount": amount, "filled_at": filled_at})
    if not selected:
        return {}
    qty_sum = sum(x["qty"] for x in selected)
    amount_sum = sum(x["amount"] for x in selected)
    avg_price = amount_sum / qty_sum if qty_sum > 0 else 0.0
    times = [x["filled_at"] for x in selected if x.get("filled_at")]
    return {
        "source": "toss_closed_orders",
        "order_count": len(selected),
        "qty": qty_sum,
        "amount": amount_sum,
        "avg_price": avg_price,
        "first_at": min(times).strftime("%Y-%m-%d %H:%M") if times else "",
        "last_at": max(times).strftime("%Y-%m-%d %H:%M") if times else "",
    }


def _summarize_orderbook_for_liquidity(orderbook: dict) -> dict:
    """Toss/브로커별 호가 응답 모양이 달라도 매도 난이도에 필요한 값만 최대한 추출한다."""
    if not isinstance(orderbook, dict) or not orderbook:
        return {}

    def _levels(*keys: str) -> list[dict]:
        for key in keys:
            raw = orderbook.get(key)
            if isinstance(raw, list):
                return [x for x in raw if isinstance(x, dict)]
        return []

    asks = _levels("asks", "askPrices", "sell", "sellQuotes", "askQuotes")
    bids = _levels("bids", "bidPrices", "buy", "buyQuotes", "bidQuotes")
    units = _levels("orderbookUnits", "orderBookUnits", "levels", "quotes")
    if units and not asks and not bids:
        asks = units
        bids = units

    def _first_price(rows: list[dict], side: str) -> float | None:
        candidates = (
            (f"{side}Price", f"{side}_price", f"{side}Prc"),
            ("price", "quotePrice"),
        )
        for row in rows:
            for group in candidates:
                for key in group:
                    val = _optional_float(row.get(key))
                    if val and val > 0:
                        return val
        direct = _optional_float(orderbook.get(f"{side}Price") or orderbook.get(f"best{side.title()}Price"))
        return direct if direct and direct > 0 else None

    def _side_value(rows: list[dict], side: str) -> float:
        total = 0.0
        qty_keys = (f"{side}Quantity", f"{side}_quantity", f"{side}Qty", "quantity", "qty")
        price_keys = (f"{side}Price", f"{side}_price", f"{side}Prc", "price", "quotePrice")
        for row in rows[:5]:
            qty = None
            price = None
            for key in qty_keys:
                qty = _optional_float(row.get(key))
                if qty is not None:
                    break
            for key in price_keys:
                price = _optional_float(row.get(key))
                if price is not None:
                    break
            if qty and price:
                total += qty * price
        return total

    ask = _first_price(asks, "ask")
    bid = _first_price(bids, "bid")
    if ask is None:
        ask = _optional_float(orderbook.get("askPrice") or orderbook.get("bestAskPrice"))
    if bid is None:
        bid = _optional_float(orderbook.get("bidPrice") or orderbook.get("bestBidPrice"))
    spread_pct = ((ask - bid) / bid * 100.0) if ask and bid and bid > 0 and ask >= bid else None
    bid_value = _side_value(bids, "bid")
    return {
        "ask": ask,
        "bid": bid,
        "spread_pct": spread_pct,
        "bid_value": bid_value,
        "raw_present": True,
    }


def _build_20h_recommendation_context(item: dict, rec_date_iso: str) -> dict:
    code = _display_stock_code(item.get("stock_code"))
    ctx: dict = {
        "code": code,
        "market_tag": _market_tag(item.get("name", ""), code, item),
        "errors": [],
    }
    anchor = _recommend_anchor_dt(item, rec_date_iso)
    try:
        from stock import toss_api as toss

        if not toss.is_configured():
            ctx["errors"].append("토스 API 키 미설정")
            return ctx
        try:
            info = toss.get_stock_info(code)
            ctx["stock_info"] = info
            detail = info.get("koreanMarketDetail") if isinstance(info, dict) else {}
            if isinstance(detail, dict) and detail.get("nxtSupported") is not None:
                ctx["nxt_supported"] = bool(detail.get("nxtSupported"))
        except Exception as e:
            ctx["errors"].append(f"종목정보 조회 실패: {e}")
        try:
            price = toss.get_current_price(code)
            ctx["current_price"] = _optional_float(price.get("price"))
            ctx["current_price_at"] = price.get("timestamp")
        except Exception as e:
            ctx["errors"].append(f"현재가 조회 실패: {e}")
        try:
            orderbook = toss.get_orderbook(code, timeout=5.0, max_attempts=2)
            ctx["orderbook"] = _summarize_orderbook_for_liquidity(orderbook)
        except Exception as e:
            ctx["orderbook"] = {}
            ctx["errors"].append(f"호가 조회 실패: {e}")
        try:
            candles = toss.get_candle_rows(code, interval="1d", count=80)
            ctx["daily"] = _daily_metrics_from_candles(candles)
        except Exception as e:
            ctx["errors"].append(f"일봉 조회 실패: {e}")
        try:
            rows = toss.get_minute_chart_for_date(code, anchor.date())
            ctx["minute_windows"] = [
                _minute_window_summary(rows, "14:50", "15:00"),
                _minute_window_summary(rows, "15:00", "15:10"),
                _minute_window_summary(rows, "15:10", "15:20"),
                _minute_window_summary(rows, "15:20", "15:30"),
            ]
            ctx["minute_windows"] = [x for x in ctx["minute_windows"] if x]
        except Exception as e:
            ctx["errors"].append(f"분봉 조회 실패: {e}")
        try:
            orders = toss.get_closed_orders(symbol=code, from_date=anchor.date(), to_date=anchor.date(), limit=100)
            ctx["buy"] = _buy_snapshot_from_orders(orders, anchor_dt=anchor)
        except Exception as e:
            ctx["errors"].append(f"매수 주문 조회 실패: {e}")
    except Exception as e:
        ctx["errors"].append(f"토스 모듈 조회 실패: {e}")

    try:
        from stock.data import get_investor_trading_raw

        ctx["investor_intraday"] = get_investor_trading_raw(code, days=1)
        ctx["investor_after"] = get_investor_trading_raw(code, days=3)
        ctx["investor"] = ctx.get("investor_after") or ctx.get("investor_intraday")
    except Exception as e:
        logger.debug("20h investor lookup failed (%s): %s", code, e)
    return ctx


def _buy_quality_text(recommend_price: float | None, buy: dict, bucket: str) -> str:
    if not recommend_price or not buy:
        return "실제 매수 미확인이라 진입 품질은 보류합니다."
    avg = _optional_float(buy.get("avg_price"))
    if not avg or avg <= 0:
        return "실제 매수 미확인이라 진입 품질은 보류합니다."
    diff_pct = (avg - recommend_price) / recommend_price * 100.0
    if diff_pct <= 0:
        return "추천가보다 유리하게 잡혀 진입 품질은 좋습니다."
    if diff_pct <= 0.5:
        return "추천가보다 조금 높지만 허용 가능한 진입입니다."
    if diff_pct <= 1.0:
        return "추천가보다 높게 잡혀 내일 초반 매도 기준을 빡빡하게 봐야 합니다."
    if str(bucket or "").lower() == "risk":
        return "위험 버킷에서 추천가보다 1% 이상 높게 잡혀 기대값이 꽤 깎였습니다."
    return "추천가보다 1% 이상 높게 잡혀 내일 초반 본전 관리가 중요합니다."


def _format_key_levels(levels: dict, recommend_price: float | None) -> str:
    plus3 = levels.get("target_3pct") or (recommend_price * 1.03 if recommend_price else None)
    stop = levels.get("stop_5pct") or (recommend_price * 0.95 if recommend_price else None)
    return f"+3% {_fmt_money(plus3)} / -5% {_fmt_money(stop)}"


def _format_20h_recommendation_detail(item: dict, ctx: dict, *, rec_date_iso: str, index: int, total: int) -> str:
    code = html.escape(str(ctx.get("code") or _display_stock_code(item.get("stock_code"))), quote=False)
    name = html.escape(str(item.get("name") or code), quote=False)
    market_tag = html.escape(str(ctx.get("market_tag") or _market_tag(item.get("name", ""), code, item)), quote=False)
    bucket = str(item.get("bucket") or "").lower()
    bucket_ko = "메인" if bucket == "main" else "위험"
    recommend_price = _optional_float(item.get("entry_price_locked") or item.get("current_price") or item.get("close_price"))
    current_price = (
        _optional_float(ctx.get("current_price"))
        or _optional_float((ctx.get("daily") or {}).get("last", {}).get("close"))
        or _optional_float(item.get("close_price"))
    )
    rec_to_close = ((current_price - recommend_price) / recommend_price * 100.0) if recommend_price and current_price else None
    score = _optional_float(item.get("screen_score")) or 0.0
    legacy_score = _optional_float(item.get("legacy_screen_score"))
    edge_score = _optional_float(item.get("overnight_edge_score"))
    main_threshold = 66.0
    daily = ctx.get("daily") or {}
    buy = ctx.get("buy") or {}
    buy_avg = _optional_float(buy.get("avg_price"))
    buy_qty = _optional_float(buy.get("qty"))
    buy_amount = _optional_float(buy.get("amount"))
    buy_vs_rec_amount = (buy_avg - recommend_price) if buy_avg and recommend_price else None
    buy_vs_rec_pct = (buy_vs_rec_amount / recommend_price * 100.0) if buy_vs_rec_amount is not None and recommend_price else None
    breakeven = (buy_amount / (buy_qty * 0.998)) if buy_amount and buy_qty else None

    axes = ((item.get("overnight_technical") or {}).get("axes") or {})
    momentum = axes.get("momentum") or {}
    volume_flow = axes.get("volume_flow") or {}
    levels = (item.get("overnight_technical") or {}).get("levels") or {}
    investor = ctx.get("investor") or {}
    inv_foreign = _optional_float(investor.get("foreign") if investor else item.get("inv_foreign"))
    inv_inst = _optional_float(investor.get("inst") if investor else item.get("inv_inst"))
    inv_source = str(investor.get("source") or "").strip() if investor else ""
    risk_warnings = [str(x) for x in (item.get("risk_warnings") or []) if x]
    allocation_map = _seed_allocation_map([item])
    allocation = allocation_map.get(_display_stock_code(item.get("stock_code"))) or {}
    liquidity = _exit_liquidity_profile(item, ctx)
    seed_pct = _fmt_seed_pct(allocation.get("pct", 100.0 if total == 1 else None))

    buy_line = "- 실제 매수: 미확인"
    if buy_avg and buy_qty:
        at = str(buy.get("last_at") or buy.get("first_at") or "").strip()
        at_text = f" / {html.escape(at, quote=False)}" if at else ""
        buy_line = f"- 매수: {_fmt_money(buy_avg, decimals=2)} / {_fmt_qty(buy_qty)}{at_text}"

    buy_gap_line = "- 추천가 대비: 미확인"
    if buy_vs_rec_pct is not None:
        buy_gap_line = f"- 추천가 대비: {buy_vs_rec_amount:+,.0f}원 / {buy_vs_rec_pct:+.2f}%"

    market_note = "NXT 가능" if ctx.get("nxt_supported") else "NXT 미지원"
    if ctx.get("nxt_supported") is None:
        market_note = "NXT 여부 미확인"
    eval_window = "08:00" if str(ctx.get("market_tag")) == "[NXT]" else "09:00"
    score_tail = f" / 기존 {legacy_score:.1f} / edge {edge_score:.1f}" if legacy_score is not None and edge_score is not None else ""
    inv_flips = _investor_flip_lines(item, ctx)
    after_source = str((ctx.get("investor_after") or investor or {}).get("source") or inv_source or "").strip()
    inv_line = (
        f"- 수급({after_source or '확인'}): 외국인 {_fmt_signed_qty(inv_foreign)} / "
        f"기관 {_fmt_signed_qty(inv_inst)} / 개인 {_fmt_signed_qty((ctx.get('investor_after') or investor or {}).get('indiv'))}"
        if inv_foreign is not None and inv_inst is not None
        else "- 수급: 미확인"
    )
    flip_line = "- 수급 전환: " + (" / ".join(inv_flips) if inv_flips else "없음")
    warnings_text = " / ".join(risk_warnings[:2]) if risk_warnings else "특이 없음"

    lines = [
        f"🔎 <b>[20:00 점검 {index}/{total}] {market_tag} {name}({code})</b>",
        f"- 시드 {seed_pct} / 매도 {liquidity['grade']}({liquidity['label']}) / {market_note}",
        f"- 추천가 {_fmt_money(recommend_price)} → 현재 {_fmt_money(current_price)} ({_fmt_pct(rec_to_close)})",
        buy_line,
        buy_gap_line,
        f"- 점수: {score:.1f}{score_tail}",
        inv_line,
        flip_line,
        f"- 유동성: 거래대금 {_fmt_money(liquidity.get('trading_value'), fallback='미확인')} / 체결강도 {liquidity.get('execution_strength', 0):.1f} / {html.escape(liquidity.get('orderbook_note') or '호가 미확인', quote=False)}",
        f"- 매도: {html.escape(_compact_sell_tip(liquidity), quote=False)}",
        f"- 기준: {eval_window} 첫 체결 우선 / {_format_key_levels(levels, recommend_price)}",
        f"- 주의: {html.escape(warnings_text, quote=False)}",
        f"- 판단: {_buy_quality_text(recommend_price, buy, bucket)}",
    ]

    if ctx.get("errors"):
        lines.append(f"조회 메모: {html.escape(' / '.join(str(x)[:60] for x in ctx['errors'][:2]), quote=False)}")
    return "\n".join(lines)


def _format_20h_recommendation_summary(items: list[dict], contexts: list[dict], *, rec_date_iso: str) -> str:
    total = len(items)
    main = sum(1 for x in items if str(x.get("bucket") or "").lower() == "main")
    risk = total - main
    confirmed = 0
    seed = 0.0
    slippages = []
    rows = []
    allocation_map = _seed_allocation_map(items)
    for item, ctx in zip(items, contexts):
        code = _display_stock_code(item.get("stock_code"))
        name = str(item.get("name") or code)
        alloc = allocation_map.get(code) or {}
        profile = alloc.get("profile") or _exit_liquidity_profile(item, ctx)
        flips = _investor_flip_lines(item, ctx)
        flip_text = " / ".join(flips) if flips else "없음"
        rec = _optional_float(item.get("entry_price_locked") or item.get("current_price") or item.get("close_price"))
        buy = ctx.get("buy") or {}
        avg = _optional_float(buy.get("avg_price"))
        qty = _optional_float(buy.get("qty"))
        if avg and qty:
            confirmed += 1
            seed += avg * qty
            if rec:
                slippages.append((avg - rec) / rec * 100.0)
            rows.append(
                "\n".join(
                    [
                        f"- {html.escape(name, quote=False)}",
                        f"  시드 {_fmt_seed_pct(alloc.get('pct'))} / 매도 {profile['grade']}",
                        f"  매수 {_fmt_money(avg, decimals=2)}",
                        f"  수급전환 {html.escape(flip_text, quote=False)}",
                    ]
                )
            )
        else:
            rows.append(
                "\n".join(
                    [
                        f"- {html.escape(name, quote=False)}",
                        f"  시드 {_fmt_seed_pct(alloc.get('pct'))} / 매도 {profile['grade']}",
                        "  매수 미확인",
                        f"  수급전환 {html.escape(flip_text, quote=False)}",
                    ]
                )
            )
    avg_slip = sum(slippages) / len(slippages) if slippages else None
    lines = [
        f"📌 <b>[20:00 요약]</b> {html.escape(rec_date_iso, quote=False)}",
        f"추천 {total}종목(메인 {main}/위험 {risk}) | 매수확인 {confirmed}/{total}",
        f"투입 {_fmt_money(seed)} | 평균 괴리 {_fmt_pct(avg_slip)}",
        "",
    ]
    lines.extend(rows)
    return "\n".join(lines)


async def job_close_issue_check(context: ContextTypes.DEFAULT_TYPE):
    """20:00 — 15시 추천 종목 상세 점검(실제 매수/종가/내일 기준)."""
    now = datetime.now(tz=_KST)
    if now.weekday() not in _WEEKDAYS or not is_market_day(now):
        return
    key = now.strftime("%Y-%m-%d")
    store = _load_daily_recommendations()
    payload = store.get(key, {})
    items = payload.get("items", [])
    if not items:
        _record_job_run("job_close_issue_check")
        return

    items = _dedupe_stocks_by_code(items)
    contexts: list[dict] = []
    ok = await _send_with_plain_fallback(
        f"🌙 <b>[20:00 점검]</b> {html.escape(key, quote=False)} 추천 {len(items)}종목",
        label="20:00 recommendation detail start",
    )
    for idx, item in enumerate(items, 1):
        detail_context = await _run_sync(_build_20h_recommendation_context, item, key)
        contexts.append(detail_context)
        text = _format_20h_recommendation_detail(item, detail_context, rec_date_iso=key, index=idx, total=len(items))
        ok = bool(await _send_with_plain_fallback(text, label=f"20:00 recommendation detail {idx}")) and ok
    summary = _format_20h_recommendation_summary(items, contexts, rec_date_iso=key)
    ok = bool(await _send_with_plain_fallback(summary, label="20:00 recommendation detail summary")) and ok
    if not ok:
        logger.warning("20:00 추천 상세 점검 텔레그램 전송 중 일부 실패")
    _record_job_run("job_close_issue_check")


async def resend_20h_recommendation_detail(
    rec_date_iso: str | None = None,
    *,
    only_code: str | None = None,
) -> bool:
    """
    저장된 15시 추천을 기준으로 20시 상세 점검 DM을 다시 보낸다.
    only_code를 주면 해당 종목만 골라 보낸다.
    """
    key = rec_date_iso or datetime.now(tz=_KST).strftime("%Y-%m-%d")
    code_filter = _display_stock_code(only_code or "")
    store = _load_daily_recommendations()
    payload = store.get(key, {})
    items = _dedupe_stocks_by_code(payload.get("items", []))
    if code_filter:
        items = [x for x in items if _display_stock_code(x.get("stock_code")) == code_filter]

    if not items:
        target = f"{key} {code_filter}" if code_filter else key
        return await _send_with_plain_fallback(
            f"⚠️ <b>[20:00 추천 상세 점검 재전송]</b> {html.escape(target, quote=False)} 저장 추천을 찾지 못했습니다.",
            label="20:00 recommendation detail resend empty",
        )

    contexts: list[dict] = []
    title = f"{key} 15시 추천 {len(items)}종목"
    if code_filter:
        title += f" ({code_filter})"
    ok = await _send_with_plain_fallback(
        f"🌙 <b>[20:00 점검 재전송]</b> {html.escape(title, quote=False)}",
        label="20:00 recommendation detail resend start",
    )
    for idx, item in enumerate(items, 1):
        detail_context = await _run_sync(_build_20h_recommendation_context, item, key)
        contexts.append(detail_context)
        text = _format_20h_recommendation_detail(item, detail_context, rec_date_iso=key, index=idx, total=len(items))
        ok = bool(await _send_with_plain_fallback(text, label=f"20:00 recommendation detail resend {idx}")) and ok
    summary = _format_20h_recommendation_summary(items, contexts, rec_date_iso=key)
    ok = bool(await _send_with_plain_fallback(summary, label="20:00 recommendation detail resend summary")) and ok
    if not ok:
        logger.warning("20:00 추천 상세 점검 재전송 중 일부 실패")
    return ok


def _get_today_str() -> str:
    from datetime import datetime
    return datetime.now(tz=_KST).strftime("%Y-%m-%d (%a)")


def _is_adaptive_weight_meaningful(w: dict, w7: dict) -> bool:
    """학습 신호가 없으면(전부 1.0) 가중치 메시지를 생략한다."""
    keys = ("news", "flow", "quant", "theme")
    if int(w.get("sample", 0) or 0) < 4:
        return False
    for k in keys:
        now_v = float(w.get(k, 1.0) or 1.0)
        prev_v = float(w7.get(k, 1.0) or 1.0)
        if abs(now_v - 1.0) >= 0.005:
            return True
        if abs(now_v - prev_v) >= 0.005:
            return True
    return False

async def job_update_holidays(context: ContextTypes.DEFAULT_TYPE):
    """매일 10:00 — (1) 매월 25일 다음 달 공휴일 갱신, (2) 내일 휴장일이면 안내."""
    now = datetime.now(tz=_KST)
    try:
        from utils.market_calendar import update_next_month, is_tomorrow_market_day

        # 1) 매월 25일: 다음 달 공휴일 갱신
        if now.day == 25:
            updated = await _run_sync(update_next_month, now)
            if updated:
                await _run_sync(send_message,
                    f"📅 <b>[공휴일 업데이트]</b>\n"
                    f"다음 달 공휴일 {len(updated)}건이 등록되었습니다.\n"
                    f"{', '.join(updated[:5])}" +
                    (" …" if len(updated) > 5 else "")
                )
            else:
                await _run_sync(send_message,
                    "📅 <b>[공휴일 업데이트]</b>\n다음 달은 등록된 공휴일이 없습니다."
                )

        # 2) 매일: 다음날 휴장 여부 DM 안내
        if not is_tomorrow_market_day():
            tomorrow = now + timedelta(days=1)
            date_str = tomorrow.strftime("%m월 %d일")
            await _run_sync(send_message,
                f"📅 <b>[내일 휴장 안내(10시)]</b>\n\n"
                f"내일 {date_str}은 휴장일입니다.\n"
                f"아침 브리핑과 실시간 알림은 발송되지 않습니다."
            )
    except Exception as e:
        logger.error("공휴일 업데이트 오류: %s", e, exc_info=True)


async def job_holiday_notice(context: ContextTypes.DEFAULT_TYPE):
    """매일 20:00 — 내일이 휴장일이면 알람."""
    try:
        from utils.market_calendar import is_tomorrow_market_day
        if is_tomorrow_market_day():
            _record_job_run("job_holiday_notice")
            return
        tomorrow = datetime.now(tz=_KST) + timedelta(days=1)
        date_str = tomorrow.strftime("%m월 %d일")
        await _run_sync(send_message,
            f"📅 <b>[휴장 안내]</b>\n\n"
            f"내일 {date_str}은 휴장일입니다.\n"
            f"아침 브리핑과 실시간 알림은 발송되지 않습니다.\n\n"
            f"편안한 밤 되세요 🌙"
        )
        _record_job_run("job_holiday_notice")
    except Exception as e:
        logger.error("휴장 안내 오류: %s", e, exc_info=True)


async def _send_month_end_report(*, now_kst: datetime, force: bool = False) -> bool:
    from stock.backtest import (
        generate_monthly_ai_report,
        get_period_outcome_stats,
        get_report_for_period,
    )

    month_key = now_kst.strftime("%Y-%m")
    loop = asyncio.get_event_loop()
    state = _load_monthly_report_state()
    if not force and state.get("last_sent_month") == month_key:
        logger.info("월말 리포트 이미 전송됨 (%s)", month_key)
        return False
    if not force and not _is_month_end_kst(now_kst):
        return False

    since_date = now_kst.date().replace(day=1)
    until_date = now_kst.date()
    as_of_utc = now_kst.astimezone(pytz.UTC)

    await _run_sync(
        send_message,
        f"📆 <b>[월말 자동 리포트]</b> {month_key} 월간 성과를 정리해 보냅니다...",
    )

    report = await loop.run_in_executor(
        None,
        lambda: get_report_for_period(
            since_date=since_date,
            until_date=until_date,
            as_of=as_of_utc,
            title=f"백테스트 성적표 ({month_key} 월간)",
        ),
    )
    await _send_with_plain_fallback(report, label="month-end report")

    stats = await loop.run_in_executor(
        None,
        lambda: get_period_outcome_stats(
            since_date=since_date,
            until_date=until_date,
            as_of=as_of_utc,
        ),
    )
    by_bucket = stats.get("by_bucket") or {}
    bucket_lines: list[str] = []
    label_map = {
        "main": "메인",
        "risk": "위험",
    }
    for key in ("main", "risk"):
        b = by_bucket.get(key)
        if not b:
            continue
        bucket_lines.append(
            f"- {label_map.get(key,key)}: {int(b.get('wins',0))}승/{int(b.get('losses',0))}패 / -5%터치 {int(b.get('stop_touches',0))}건"
        )
    bucket_block = ("\n" + "\n".join(bucket_lines)) if bucket_lines else ""
    await _run_sync(
        send_message,
        (
            "📈 <b>[월간 확률 분석]</b>\n"
            f"- 기간: {stats.get('since_date')} ~ {stats.get('until_date')}\n"
            f"- 평균 수익률: {float(stats.get('avg_return', 0.0)):+.2f}%\n"
            f"- 승: {int(stats.get('wins', 0))}건 ({float(stats.get('win_rate', 0.0)):.1f}%)\n"
            f"- 패: {int(stats.get('losses', 0))}건 ({float(stats.get('loss_rate', 0.0)):.1f}%)\n"
            f"- -5% 터치: {int(stats.get('stop_touches', 0))}건 ({float(stats.get('stop_touch_rate', 0.0)):.1f}%)"
            + bucket_block
        ),
    )

    ai_report = await loop.run_in_executor(
        None,
        lambda: generate_monthly_ai_report(
            since_date=since_date,
            until_date=until_date,
            as_of=as_of_utc,
        ),
    )
    if ai_report:
        header = (
            f"🧠 <b>[월말 AI 상세 보고]</b> {month_key}\n"
            "요청사항: 쉬운 단어로, 끊기지 않게 분할 전송\n\n"
        )
        await _send_with_plain_fallback(header + ai_report, label="month-end AI report")

    state["last_sent_month"] = month_key
    state["last_sent_at"] = now_kst.strftime("%Y-%m-%dT%H:%M:%S")
    _save_monthly_report_state(state)
    return True


async def job_month_end_report(context: ContextTypes.DEFAULT_TYPE):
    """매일 20:00 체크. 말일이면 월간 리포트 자동 전송."""
    try:
        now = datetime.now(tz=_KST)
        sent = await _send_month_end_report(now_kst=now, force=False)
        if sent:
            _record_job_run("job_month_end_report")
    except Exception as e:
        logger.error("월말 리포트 오류: %s", e, exc_info=True)


async def send_month_end_report_now(force: bool = True) -> bool:
    """수동 테스트/재전송용."""
    now = datetime.now(tz=_KST)
    return await _send_month_end_report(now_kst=now, force=force)


async def job_missed_schedule_catchup(context: ContextTypes.DEFAULT_TYPE):
    """
    절전/슬립 등으로 `run_daily` 틱이 사라질 때 12:00 정오 피드백 등이 통째로 빠질 수 있다.
    `main.py` 부팅 시 `boot_catchup`은 재시작할 때만 돌기 때문에, **이미 봇이 켜진 채**로 낮잠만 잔 경우
    복구되지 않는다. `boot_catchup`과 동일한 `_should_run` 판정으로 주기적으로 누락을 메운다.
    (async job을 `await`하므로 `asyncio.run` 중첩이 없다.)
    """
    try:
        from boot_catchup import _load_state, _should_run, _JOBS, _is_market_day
    except Exception as e:
        logger.error("missed catch-up import 실패: %s", e)
        return
    if not _is_market_day():
        return
    state = _load_state()
    for job_name, scheduled, desc in _JOBS:
        if not _should_run(job_name, scheduled, state):
            continue
        func = globals().get(job_name)
        if not callable(func):
            logger.error("missed catch-up: unknown job %s", job_name)
            continue
        logger.info(
            "[로컬] missed schedule catch-up: %s (%s, %s)",
            job_name,
            desc,
            scheduled.strftime("%H:%M"),
        )
        try:
            await func(context)
        except Exception as e:
            logger.error("missed catch-up 실패 %s: %s", job_name, e, exc_info=True)
        state = _load_state()


async def job_trace_recommended_sells(context: ContextTypes.DEFAULT_TYPE):
    """장전~정오 전: 직전 추천 종목 SELL orderId 조회 전용 추적."""
    now = datetime.now(tz=_KST)
    if not is_market_day(now):
        return
    cur = now.time()
    if cur < time(7, 55) or cur >= time(12, 0):
        return
    try:
        from stock.toss_order_tracker import poll_recommended_sell_orders

        result = await _run_sync(poll_recommended_sell_orders, now)
        if result.get("captured") or result.get("updated"):
            logger.info("추천 매도 주문 추적: %s", result)
    except Exception as e:
        logger.error("추천 매도 주문 추적 실패: %s", e, exc_info=True)


def setup_jobs(application):
    job_queue = application.job_queue
    job_names = [
        "실시간알림",
        "추천매도추적",
        "놓친스케줄복구",
        "아침뉴스요약",
        "정오피드백",
        "뉴스다이제스트",
        "오버나이트추천",
        "야간시그널탐지",
        "장마감재점검",
        "20시추천상세점검",
        "월말리포트",
        "공휴일업데이트",
        "휴장일안내",
    ]
    # 재초기화/재연결 시 동일 이름 잡이 누적되지 않도록 선제 제거.
    for name in job_names:
        for job in job_queue.get_jobs_by_name(name):
            job.schedule_removal()

    # v2.0: 단일 로컬 인스턴스 — 전체 기능 등록
    job_queue.run_repeating(
        job_realtime_alerts,
        interval=REALTIME_INTERVAL_SECONDS,
        first=10,
        name="실시간알림",
        job_kwargs={"max_instances": 2, "coalesce": True, "misfire_grace_time": 60},
    )
    job_queue.run_repeating(
        job_trace_recommended_sells,
        interval=20,
        first=15,
        name="추천매도추적",
        job_kwargs={"max_instances": 1, "coalesce": True, "misfire_grace_time": 30},
    )
    job_queue.run_repeating(
        job_missed_schedule_catchup,
        interval=600,
        first=120,
        name="놓친스케줄복구",
    )
    if ENABLE_MORNING_NEWS_REPORT:
        job_queue.run_daily(job_morning_review,   time=time(7,  0,  tzinfo=_KST), days=_WEEKDAYS, name="아침뉴스요약")
    job_queue.run_daily(job_noon_feedback,        time=time(12, 0,  tzinfo=_KST), days=_WEEKDAYS, name="정오피드백")
    job_queue.run_daily(job_news_digest,          time=time(14, 50, tzinfo=_KST), days=_WEEKDAYS, name="뉴스다이제스트")
    job_queue.run_daily(job_swing_recommendation, time=time(15, 0,  tzinfo=_KST), days=_WEEKDAYS, name="오버나이트추천")
    job_queue.run_daily(job_close_issue_check,    time=time(20, 0,  tzinfo=_KST), days=_WEEKDAYS, name="20시추천상세점검")
    job_queue.run_daily(job_month_end_report,     time=time(20, 0,  tzinfo=_KST), days=tuple(range(7)), name="월말리포트")
    # 공휴일 관리 (매일 체크, 25일에만 업데이트 실행)
    job_queue.run_daily(job_update_holidays,      time=time(10, 0, tzinfo=_KST), days=tuple(range(7)), name="공휴일업데이트")
    job_queue.run_daily(job_holiday_notice,       time=time(20, 0, tzinfo=_KST), days=tuple(range(7)), name="휴장일안내")
    logger.info("봇 잡 등록 완료 (전체 기능)")

    logger.info("자동 스케줄 등록 완료 (로컬 단일봇)")
    if ENABLE_MORNING_NEWS_REPORT:
        logger.info(" - 07:00 아침 뉴스 요약")
    else:
        logger.info(" - 07:00 아침 뉴스 요약: 비활성화 (archive/disabled)")
    logger.info(" - 12:00 정오 피드백")
    logger.info(" - 14:50 뉴스 다이제스트")
    logger.info(" - 15:00 오버나이트 스윙 추천 (모든 승인 종목)")
    logger.info(" - 19:30 야간 시그널 탐지: 비활성화 (archive/disabled)")
    logger.info(" - 20:00 추천 상세 점검 (실제 매수/종가/내일 기준)")
    logger.info(" - 20:00 월말 자동 리포트 (말일만 전송)")
    logger.info(" - 08:00~20:00 실시간 알림 (쇼트스퀴즈만 유지, 2분간격)")
    logger.info(" - 07:55~12:00 추천 종목 매도 orderId 조회 전용 추적 (20초간격)")
    logger.info(" - 10분마다 누락 스케줄 점검(절전/슬립 복구, boot_catchup와 동일 판정)")
    logger.info(" - 매월 25일 10:00 공휴일 업데이트")
    logger.info(" - 매일 20:00 휴장일 안내")
