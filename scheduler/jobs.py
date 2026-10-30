# jobs.py
# 추천·성과·휴장일 자동 스케줄
#
# 타임라인 (월~금):
#   12:00 — 어제 추천 피드백 (종목별 상세 + 학습)
#            ※ 월요일은 금요일 추천 기준 (주말 건너뜀)
#   15:00 — 오버나이트 추천
#   금요일 21:00 — 주간 보고

import asyncio
import html
import logging
import os
import re
import time as _time_module
from datetime import time, datetime, timedelta
from functools import lru_cache, partial
from contextvars import copy_context
from telegram.ext import ContextTypes
from scheduler.state import load_daily_recommendations as _load_daily_recommendations
from scheduler.state import load_job_state as _load_job_state
from scheduler.state import load_swing_progress as _load_swing_progress
from scheduler.state import save_swing_progress as _save_swing_progress
from scheduler.state import complete_swing_recommendation as _complete_swing_recommendation
from scheduler.state import load_pending_noon_feedback as _load_pending_noon_feedback
from scheduler.state import load_weekly_report_state as _load_weekly_report_state
from scheduler.state import record_job_run as _record_job_run
from scheduler.state import add_pending_noon_feedback as _add_pending_noon_feedback
from scheduler.state import complete_pending_noon_feedback as _complete_pending_noon_feedback
from scheduler.state import save_weekly_report_state as _save_weekly_report_state
from scheduler.state import save_today_filter_audit as _save_today_filter_audit
from scheduler.state import save_today_recommendations as _save_today_recommendations
from scheduler.state import should_run_job_today as _should_run_job_today
from scheduler.state import update_pending_noon_feedback as _update_pending_noon_feedback
from telegram_bot.sender import (
    begin_recommendation_issues,
    end_recommendation_issues,
    format_recommendation_issues,
    record_recommendation_issue,
    send_message,
    send_message_ok,
    send_status_alert,
    split_and_balance_html,
)
from utils.market_calendar import is_market_day
from utils.ai_output_guard import (
    contains_model_artifacts as _has_model_artifact_text,
    has_prompt_draft_artifacts,
)
import pytz

logger = logging.getLogger("sori.scheduler")

_KST = pytz.timezone("Asia/Seoul")
_PYTHON_WEEKDAYS = (0, 1, 2, 3, 4)  # datetime.weekday(): 월=0, 금=4
_TELEGRAM_WEEKDAYS = (1, 2, 3, 4, 5)  # JobQueue: 일=0, 월=1, 금=5
_swing_reco_running: bool = False
_weekly_report_running: bool = False
_CATCHUP_JOBS = (
    ("job_noon_feedback", time(12, 0), "정오 피드백"),
    ("job_swing_recommendation", time(15, 0), "오버나이트 추천"),
)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default




def _run_sync(func, *args):
    """동기 함수를 executor에서 실행 (이벤트 루프 블로킹 방지)."""
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(None, copy_context().run, func, *args)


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
        lines.append("저장된 추천이 없습니다. DB·JSON 저장 상태를 확인해 주세요.")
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
    저장된 15시 추천을 안전하게 재전송한다.
    사용 예:
      py -c "import asyncio; from scheduler.jobs import resend_saved_swing_recommendations; asyncio.run(resend_saved_swing_recommendations('2026-05-27'))"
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

    # 실제 텔레그램 제한만 sender에서 처리한다.
    header = (
        f"📌 <b>[15:00 추천 재전송]</b> {html.escape(rec_date_iso, quote=False)}\n"
        f"저장본 기준 {len(items)}종목을 다시 보냅니다."
    )
    ok_all = await _send_with_plain_fallback(
        header,
        label="15:00 saved recommendation resend header",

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
        ok_all = bool(await _send_with_plain_fallback(
            text,
            label=f"15:00 saved recommendation resend {i}",

        )) and ok_all
    return ok_all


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
    "선정 근거",
    "테마 모멘텀",
    "단기 기술 분석",
    "거래량/체결강도 해석",
    "거래량 체결강도 해석",
    "매매 전략",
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
        fallback="선정 근거: 계산된 수치를 확인하세요",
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


async def _alert_noon_sync_failure_once(rec_date: str, error: Exception) -> None:
    pending = next(
        (row for row in _load_pending_noon_feedback() if row.get("rec_date") == rec_date),
        {},
    )
    if pending.get("alerted"):
        return
    text = (
        "⚠️ <b>[12:00 실제 체결 조회 실패]</b>\n"
        "토스 주문내역을 불러오지 못했습니다.\n"
        "성과 보고는 보류하고 10분 뒤 다시 확인합니다.\n"
        "추천·체결 기록은 변경하지 않았습니다."
    )
    if await _run_sync(send_message_ok, text):
        _update_pending_noon_feedback(
            rec_date,
            alerted=True,
            first_failed_at=datetime.now(tz=_KST).strftime("%Y-%m-%dT%H:%M:%S"),
        )
    logger.error("12:00 토스 체결 조회 실패 (%s): %s", rec_date, error, exc_info=True)


def _pending_noon_row(rec_date: str) -> dict:
    return next(
        (row for row in _load_pending_noon_feedback() if row.get("rec_date") == rec_date),
        {},
    )


def _record_noon_success(rec_date: str, now: datetime) -> bool:
    if not _complete_pending_noon_feedback(rec_date):
        logger.error("12:00 대기 상태 완료 기록 실패: %s", rec_date)
        return False
    try:
        from stock.backtest import previous_recommendation_market_day

        if is_market_day(now) and previous_recommendation_market_day(now.date()).isoformat() == rec_date:
            _record_job_run("job_noon_feedback", now=now)
    except Exception as exc:
        logger.warning("12:00 정상 완료 시각 기록 보조 검사 실패: %s", exc)
    return True


async def _run_noon_feedback_for_rec_date(rec_date: str) -> bool:
    """토스 체결 동기화부터 마지막 DM까지 모두 성공해야 True."""
    try:
        from stock.backtest import (
            build_feedback_stock_detail_reports,
            build_feedback_summary_report,
            diagnose_noon_feedback_empty,
            evaluate_pending_for_rec_date,
            get_feedback_data_status,
            get_evaluated_feedback_results_for_rec_date,
        )
        from stock.toss_order_tracker import sync_toss_executions_for_rec_date

        now = datetime.now(tz=_KST)
        day_label = f"직전 추천 거래일 {rec_date}"

        try:
            sync_result = await _run_sync(sync_toss_executions_for_rec_date, rec_date)
            logger.info("12:00 토스 체결 동기화 완료 (%s): %s", rec_date, sync_result)
        except Exception as exc:
            await _alert_noon_sync_failure_once(rec_date, exc)
            return False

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
            data_status = await _run_sync(get_feedback_data_status, rec_date)
            if data_status == "no_recommendations":
                detail = await _run_sync(diagnose_noon_feedback_empty, None, rec_date)
                if not await _send_with_plain_fallback(detail, label="12:00 empty feedback"):
                    logger.error("12:00 빈 결과 안내 DM 전송 실패 — job_state 미기록")
                    return False
                return _record_noon_success(rec_date, now)
            pending = _pending_noon_row(rec_date)
            if not pending.get("price_alerted"):
                notice = (
                    "⚠️ <b>[12:00 성과 자료 대기]</b>\n"
                    "토스 체결 조회는 완료됐지만 장초반 가격 자료가 아직 준비되지 않았습니다.\n"
                    "보고서를 완료하지 않고 10분 뒤 다시 확인합니다."
                )
                if not await _send_with_plain_fallback(notice, label="12:00 pending price"):
                    return False
                _update_pending_noon_feedback(rec_date, price_alerted=True)
            logger.warning("12:00 성과 가격 대기 — 10분 뒤 재시도 (%s)", rec_date)
            return False

        pending = _pending_noon_row(rec_date)
        if not pending.get("started"):
            if not await _send_with_plain_fallback(
                f"📋 <b>[12:00 피드백]</b> {day_label} 추천 종목 결과 분석 중..."
            ):
                logger.error("12:00 시작 DM 전송 실패 — job_state 미기록")
                return False
            if not _update_pending_noon_feedback(rec_date, started=True):
                return False

        # 종목별 상세 피드백 (복사/재학습용)
        try:
            detail_reports = await _run_sync(build_feedback_stock_detail_reports, results)
            if detail_reports:
                sent_count = int(_pending_noon_row(rec_date).get("detail_sent") or 0)
                for index, detail_report in enumerate(detail_reports[sent_count:], start=sent_count + 1):
                    if not await _send_with_plain_fallback(detail_report, label="12:00 stock detail feedback"):
                        logger.error("12:00 종목별 상세 피드백 DM 전송 실패 — job_state 미기록")
                        return False
                    if not _update_pending_noon_feedback(rec_date, detail_sent=index):
                        return False
            else:
                logger.error("12:00 종목별 상세 피드백이 비어 있음 — job_state 미기록")
                return False
            summary_report = await _run_sync(build_feedback_summary_report, results)
            if summary_report:
                if not _pending_noon_row(rec_date).get("summary_sent"):
                    if not await _send_with_plain_fallback(summary_report, label="12:00 summary feedback"):
                        logger.error("12:00 요약 피드백 DM 전송 실패 — job_state 미기록")
                        return False
                    if not _update_pending_noon_feedback(rec_date, summary_sent=True):
                        return False
            else:
                logger.error("12:00 요약 피드백이 비어 있음 — job_state 미기록")
                return False
        except Exception as _de:
            logger.error("정오 상세 피드백 생성 실패 — job_state 미기록: %s", _de)
            return False

        return _record_noon_success(rec_date, now)

    except Exception as e:
        import traceback
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "12:00 피드백 오류", e, traceback.format_exc()[-600:])
        return False


async def _retry_pending_noon_feedback() -> bool:
    for row in _load_pending_noon_feedback():
        rec_date = str(row.get("rec_date") or "")[:10]
        if rec_date and not await _run_noon_feedback_for_rec_date(rec_date):
            return False
    return True


async def job_noon_feedback(context: ContextTypes.DEFAULT_TYPE):
    """거래일 12:00 — 토스 체결과 추천 성과 DM이 모두 성공할 때까지 보존."""
    now = datetime.now(tz=_KST)
    if not is_market_day(now):
        logger.info("휴장일 — job_noon_feedback skip")
        return
    from stock.backtest import previous_recommendation_market_day

    rec_date = previous_recommendation_market_day(now.date()).isoformat()
    _add_pending_noon_feedback(rec_date)
    await _retry_pending_noon_feedback()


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
    from stock.toss_order_tracker import sync_toss_executions_for_rec_date

    label = f"추천일 {rec_date_iso}"
    ok_all = True
    if not await _send_with_plain_fallback(
        f"{intro_prefix} {label} 기준 새 피드백 형식으로 다시 보냅니다.",
        label="12:00 resend intro",
    ):
        return False

    await _run_sync(sync_toss_executions_for_rec_date, rec_date_iso)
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


async def job_swing_recommendation(context: ContextTypes.DEFAULT_TYPE):
    """같은 선정·기준가격을 보관하고, 이름 한 통 → 상세 설명 순으로 미완료만 복구한다."""
    from copy import deepcopy
    from stock import analyzer, backtest, screener, theme_mapper, v3_shadow_tracker
    from telegram_bot.sender import send_error_alert

    global _swing_reco_running
    now = datetime.now(tz=_KST)
    day = now.date().isoformat()
    if not is_market_day(now) or _swing_reco_running:
        return False
    _swing_reco_running = True
    progress = {}
    issue_scope = None

    def checkpoint():
        if datetime.now(tz=_KST).date().isoformat() != day:
            raise RuntimeError("추천 날짜가 지났습니다.")
        if not _save_swing_progress(progress):
            raise OSError("추천 복구 상태 저장 실패")

    async def send_once(text, label):
        message = progress.setdefault("messages", {}).setdefault(
            label, {"parts": split_and_balance_html(text), "sent": 0})
        if not message["parts"]:
            raise ValueError("빈 추천 메시지")
        if message["sent"] == len(message["parts"]):
            return
        checkpoint()
        for part in message["parts"][message["sent"]:]:
            if not await _run_sync(send_message_ok, part):
                raise ConnectionError("추천 DM 전송 실패")
            message["sent"] += 1
            checkpoint()

    try:
        if str(_load_job_state().get("job_swing_recommendation") or "").startswith(day):
            return True
        progress = _load_swing_progress(day)
        issue_scope = begin_recommendation_issues(progress.setdefault("issues", []))
        checkpoint()
        if "selection" not in progress:
            themes = await _run_sync(partial(theme_mapper.get_rising_themes, min_diff=3.0, limit=5))
            candidates = await _run_sync(partial(theme_mapper.get_broad_swing_candidates, themes=themes))
            checkpoint()
            excluded_today = {code for issue in progress["issues"] if issue.get("reason") == "체결강도 미수신"
                              for code in issue.get("codes", [])}
            candidates = [item for item in candidates if item.get("stock_code") not in excluded_today]
            if not candidates:
                await send_once("⚠️ 추천에 필요한 후보 자료가 없습니다. 다음 복구 때 다시 확인합니다.", "empty")
                return False
            buckets = await _run_sync(partial(screener.screen_stocks, candidates,
                                               bucket_mode="mixed_v2", use_adaptive_weights=False,
                                               include_v3_shadow=True))
            picks = _dedupe_stocks_by_code((buckets.get("main") or []) + (buckets.get("risk") or []))[:2]
            if not picks:
                await send_once("⚠️ 이번 검사에서 추천을 확정하지 못했습니다. 자료와 선정 조건을 다시 확인합니다.", "empty")
                return False
            for rank, item in enumerate(picks, 1):
                price = int(item.get("current_price") or 0)
                if price <= 0:
                    raise ValueError("추천 기준가격 없음")
                item["entry_price_locked"] = price
                item["recommendation_rank"] = rank
                item["theme"] = item.get("theme") or "테마 알 수 없음"
            progress["selection"] = picks
            progress["audit"] = buckets.get("filter_audit") or {}
            if candidates[0].get("candidate_pool_coverage"):
                progress["audit"]["market_coverage"] = candidates[0]["candidate_pool_coverage"]
            progress["shadow"] = buckets.get("v3_shadow_variants") or {}
            checkpoint()

        picks = progress["selection"]
        # 저장 성공을 먼저 확인한다. AI는 이 가격·선정·순위를 바꾸지 못한다.
        saved = progress.setdefault("db_saved", [])
        for item in picks:
            code = item["stock_code"]
            if code not in saved:
                if not await _run_sync(partial(backtest.record_recommendation, item, rec_date=day)):
                    raise OSError("추천 DB 기록 실패")
                saved.append(code)
                checkpoint()
        names = " · ".join(html.escape(str(item.get("name") or item["stock_code"])) for item in picks)
        started = picks[0].get("candidate_collection_started_at")
        completed = picks[0].get("candidate_collection_completed_at")
        period = (f"\n시세 수집: {datetime.fromisoformat(started).astimezone(_KST):%H:%M:%S}"
                  f"~{datetime.fromisoformat(completed).astimezone(_KST):%H:%M:%S} (한국시간)") if started and completed else ""
        await send_once(f"🚨 <b>오늘 추천: {names}</b>{period}", "names")
        # 이름을 모두 전달했으므로 두 종목 모두 실제 발송 추천이다.
        if not _save_today_recommendations(picks, now=now):
            raise OSError("추천은 전달됐지만 JSON 기록 저장 실패")

        for rank, item in enumerate(picks, 1):
            code = item["stock_code"]
            prepared = progress.setdefault("prepared", {})
            if code not in prepared:
                explanation_input = deepcopy(item)
                try:
                    report = await analyzer.analyze_swing(explanation_input)
                except Exception as error:
                    await _run_sync(send_error_alert, "추천 AI 설명", error)
                    report = ""
                if not report or _has_model_artifact_text(report) or has_prompt_draft_artifacts(report):
                    record_recommendation_issue("AI 설명", "응답 없음 또는 형식 오류", target=item.get("name", code),
                                                handling="계산된 수치 설명으로 대체")
                    report = f"선정 근거: 규칙 점수 {float(item.get('screen_score') or 0):.1f}점. 계산된 자료를 기준으로 선정했습니다."
                issue_labels = explanation_input.get("ai_explanation_issue_labels") or []
                for label in issue_labels:
                    record_recommendation_issue("AI 설명", label, target=item.get("name", code),
                                                handling="계산된 수치 설명으로 대체")
                warnings = " / ".join(str(x) for x in item.get("risk_warnings") or [])
                prepared[code] = (
                    f"<b>[추천 {rank}/{len(picks)}] {html.escape(str(item.get('name') or code))}</b>\n"
                    f"테마: {html.escape(item.get('theme') or '테마 알 수 없음')}\n"
                    f"진입 기준가: {item['entry_price_locked']:,}원\n"
                    + (f"⚠️ 주의: {html.escape(warnings)}\n" if warnings else "")
                    + html.escape(_compact_swing_report(report), quote=False)
                )
                checkpoint()
            await send_once(prepared[code], f"recommendation:{code}")

        # 기존 복구 기록의 AI 항목도 새 오류 요약에 합친다.
        for issue in progress.pop("ai_issues", []):
            for reason in issue.get("reasons", []):
                record_recommendation_issue("AI 설명", reason, target=issue.get("name", ""),
                                            handling="계산된 수치 설명으로 대체")
        if not progress.get("shadow_saved"):
            try:
                await _run_sync(partial(v3_shadow_tracker.record_v3_shadow_screen, day,
                                       v2_screened=picks, v3_variants=progress["shadow"]))
                await _run_sync(v3_shadow_tracker.record_v3_shadow_selected, day, picks)
                progress["shadow_saved"] = True
                checkpoint()
            except Exception as error:
                await _run_sync(send_error_alert, "V3 비교 기록 저장", error)
                # 비교용 기록 실패는 이미 전달한 운영 추천을 무효로 만들지 않는다.
        progress["audit"]["recommendation_issues"] = deepcopy(progress["issues"])
        if not _save_today_filter_audit(progress["audit"], now):
            raise OSError("추천 검사 기록 저장 실패")
        summary = format_recommendation_issues(progress["issues"], day)
        if summary:
            pending = progress.get("messages", {}).get("issue_summary")
            if pending and pending["sent"] == 0:
                pending["parts"] = split_and_balance_html(summary)
            await send_once(summary, "issue_summary")
        if not _complete_swing_recommendation(datetime.now(tz=_KST)):
            raise OSError("추천 완료 기록 저장 실패")
        return True
    except Exception as error:
        logger.exception("추천 미완료 — 완료된 전송은 보존하고 다음 복구에서 재시도")
        if issue_scope is not None:
            try:
                checkpoint()
            except Exception:
                logger.warning("추천 오류 기록 저장 실패 — 기존 기록을 보존합니다")
        await _run_sync(send_error_alert, "15:00 추천 저장·전송", error)
        return False
    finally:
        if issue_scope is not None:
            end_recommendation_issues(issue_scope)
        _swing_reco_running = False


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


def _optional_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None







async def job_update_holidays(context: ContextTypes.DEFAULT_TYPE):
    """매일 10:00 — (1) 매월 25일 다음 달 공휴일 갱신, (2) 내일 휴장일이면 안내."""
    now = datetime.now(tz=_KST)
    try:
        from utils.market_calendar import update_next_month, is_tomorrow_market_day

        # 1) 매월 25일: 다음 달 공휴일 갱신
        if now.day == 25:
            updated = await _run_sync(update_next_month, now)
            logger.info("다음 달 공휴일 갱신 완료: %d건", len(updated))

        # 2) 매일: 다음날 휴장 여부 DM 안내
        if not is_tomorrow_market_day():
            tomorrow = now + timedelta(days=1)
            date_str = tomorrow.strftime("%m월 %d일")
            await _run_sync(send_message,
                f"📅 <b>[내일 휴장 안내(10시)]</b>\n\n"
                f"내일 {date_str}은 휴장일입니다.\n"
                f"추천과 성과 알림은 발송되지 않습니다."
            )
    except Exception as e:
        logger.error("공휴일 업데이트 오류: %s", e, exc_info=True)


def _latest_due_friday(now_kst: datetime) -> datetime:
    """현재 시각까지 발송했어야 할 가장 최근 금요일 21시."""
    friday = (now_kst - timedelta(days=(now_kst.weekday() - 4) % 7)).replace(
        hour=21, minute=0, second=0, microsecond=0
    )
    return friday - timedelta(days=7) if friday > now_kst else friday


async def _send_weekly_report(*, now_kst: datetime, report_friday: datetime) -> bool:
    from stock.backtest import get_report_for_period
    from stock.toss_order_tracker import sync_toss_executions_for_rec_dates

    global _weekly_report_running
    if _weekly_report_running:
        logger.info("주간 보고 생성 중 — 중복 실행 생략")
        return False

    friday_key = report_friday.date().isoformat()
    state = _load_weekly_report_state()
    if state.get("last_sent_week") == friday_key:
        return False

    week_number = (report_friday.day - 1) // 7 + 1
    title = f"📆 [주간 보고] {report_friday.year}년 {report_friday.month}월 {week_number}째주"
    _weekly_report_running = True
    try:
        rec_days = [(report_friday - timedelta(days=offset)).date() for offset in range(4, -1, -1)]
        try:
            sync_result = await _run_sync(
                partial(sync_toss_executions_for_rec_dates, rec_days, through_date=now_kst.date())
            )
            logger.info("주간 보고 전 토스 체결 보충 완료: %s", sync_result)
        except Exception as exc:
            from telegram_bot.sender import send_error_alert

            if state.get("last_error_week") != friday_key:
                await _run_sync(send_error_alert, "주간 실제 체결 조회 오류", exc)
                state["last_error_week"] = friday_key
                _save_weekly_report_state(state)
            return False
        loop = asyncio.get_event_loop()
        report = await loop.run_in_executor(
            None,
            lambda: get_report_for_period(
                since_date=(report_friday - timedelta(days=4)).date(),
                until_date=report_friday.date(),
                as_of=now_kst.astimezone(pytz.UTC),
                title=title,
                actual_trades=True,
            ),
        )
        if not await _send_with_plain_fallback(report, label="weekly report"):
            logger.error("주간 보고 전송 실패 — %s 다음 점검에서 재시도", friday_key)
            return False
        state.update(
            last_sent_week=friday_key,
            last_sent_at=now_kst.strftime("%Y-%m-%dT%H:%M:%S"),
        )
        state.pop("last_error_week", None)
        if not _save_weekly_report_state(state):
            logger.error("주간 보고 상태 저장 실패 — %s 다음 점검에서 재시도", friday_key)
            return False
        return True
    finally:
        _weekly_report_running = False


async def _send_missed_weekly_reports(now_kst: datetime) -> None:
    """꺼져 있던 동안 놓친 주간 보고를 오래된 순서대로 복구한다."""
    target = _latest_due_friday(now_kst)
    state = _load_weekly_report_state()
    try:
        cursor = _KST.localize(
            datetime.strptime(str(state.get("last_sent_week") or ""), "%Y-%m-%d")
        ) + timedelta(days=7)
    except ValueError:
        cursor = target

    while cursor <= target:
        try:
            if not await _send_weekly_report(now_kst=now_kst, report_friday=cursor):
                return
        except Exception as e:
            logger.error("누락 주간 보고 복구 실패 (%s): %s", cursor.date(), e, exc_info=True)
            return
        cursor += timedelta(days=7)


async def job_weekly_report(context: ContextTypes.DEFAULT_TYPE):
    """매주 금요일 21:00 주간 보고."""
    now = datetime.now(tz=_KST)
    try:
        if await _send_weekly_report(now_kst=now, report_friday=now):
            _record_job_run("job_weekly_report")
    except Exception as e:
        logger.error("주간 보고 오류: %s", e, exc_info=True)


async def job_missed_schedule_catchup(context: ContextTypes.DEFAULT_TYPE):
    """시작·절전 복귀 후 미완료 정오 피드백·주간 보고·당일 작업을 복구한다."""
    from telegram_bot.sender import retry_pending_error_alerts
    await _run_sync(retry_pending_error_alerts)
    now = datetime.now(tz=_KST)
    try:
        _load_job_state()
    except (OSError, ValueError) as error:
        from telegram_bot.sender import send_error_alert
        await _run_sync(send_error_alert, "누락 복구 상태 읽기", error)
        return
    pending_noon_ok = await _retry_pending_noon_feedback()
    await _send_missed_weekly_reports(now)
    if not is_market_day(now):
        return
    state = _load_job_state()
    for job_name, scheduled, desc in _CATCHUP_JOBS:
        if job_name == "job_noon_feedback" and not pending_noon_ok:
            continue
        if not _should_run_job_today(job_name, scheduled, state, now=now):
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
        state = _load_job_state()
        if _should_run_job_today(job_name, scheduled, state, now=datetime.now(tz=_KST)):
            logger.warning("missed catch-up 미완료: %s — 다음 점검에서 재시도", job_name)


def setup_jobs(application):
    job_queue = application.job_queue
    job_names = [
        "놓친스케줄복구",
        "정오피드백",
        "오버나이트추천",
        "야간시그널탐지",
        "장마감재점검",
        "20시추천상세점검",
        "주간리포트",
        "공휴일업데이트",
    ]
    # 재초기화/재연결 시 동일 이름 잡이 누적되지 않도록 선제 제거.
    for name in job_names:
        for job in job_queue.get_jobs_by_name(name):
            job.schedule_removal()

    # 단일 로컬 인스턴스
    job_queue.run_repeating(
        job_missed_schedule_catchup,
        interval=600,
        first=5,
        name="놓친스케줄복구",
        job_kwargs={"max_instances": 1, "coalesce": True, "misfire_grace_time": 300},
    )
    job_queue.run_daily(job_noon_feedback,        time=time(12, 0,  tzinfo=_KST), days=_TELEGRAM_WEEKDAYS, name="정오피드백")
    job_queue.run_daily(job_swing_recommendation, time=time(15, 0,  tzinfo=_KST), days=_TELEGRAM_WEEKDAYS, name="오버나이트추천")
    job_queue.run_daily(job_weekly_report,        time=time(21, 0,  tzinfo=_KST), days=(5,), name="주간리포트")
    # 공휴일 관리 (매일 체크, 25일에만 업데이트 실행)
    job_queue.run_daily(job_update_holidays,      time=time(10, 0, tzinfo=_KST), days=tuple(range(7)), name="공휴일업데이트")
    logger.info("자동 스케줄 등록 완료 (로컬 단일봇)")
    logger.info(" - 12:00 정오 피드백")
    logger.info(" - 15:00 오버나이트 스윙 추천 (선정 종목 전체)")
    logger.info(" - 금요일 21:00 실제매매 주간 보고")
    logger.info(" - 12:00 실제 체결 1회 조회, 실패 시 10분마다 완료될 때까지 복구")
    logger.info(" - 시작 5초 후·이후 10분마다 미완료 정오·주간·당일 스케줄 복구")
    logger.info(" - 매일 10:00 휴장 여부 확인·매월 25일 공휴일 업데이트")
