from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from stock.data import _norm_stk_cd
from stock.trade_review import (
    get_sell_execution_for_recommendation,
    record_execution,
)
from utils.market_calendar import is_market_day

logger = logging.getLogger("sori.stock.toss_order_tracker")

_KST = ZoneInfo("Asia/Seoul")
_STATE_PATH = Path(__file__).resolve().parent.parent / "data" / "toss_order_traces.json"


def _now_kst() -> datetime:
    return datetime.now(tz=_KST)


def _load_state() -> dict:
    if not _STATE_PATH.exists():
        return {"recs": {}}
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {"recs": {}}
    except Exception as e:
        logger.warning("Toss order trace state load failed: %s", e)
        return {"recs": {}}


def _save_state(state: dict) -> None:
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    _STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _rec_block(state: dict, rec_date: str) -> dict:
    recs = state.setdefault("recs", {})
    return recs.setdefault(rec_date, {"symbols": {}})


def _symbol_block(state: dict, rec_date: str, code: str) -> dict:
    block = _rec_block(state, rec_date)
    symbols = block.setdefault("symbols", {})
    return symbols.setdefault(code, {"orderIds": [], "status": "WATCHING"})


def _decimal_to_int(value: object) -> int:
    try:
        return int(float(str(value or "0").replace(",", "")))
    except (TypeError, ValueError):
        return 0


def _decimal_to_float(value: object) -> float:
    try:
        return float(str(value or "0").replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def _previous_market_day(day: date) -> date:
    from stock.backtest import previous_market_day

    return previous_market_day(day)


def _next_market_day(day: date) -> date:
    from stock.backtest import next_market_day

    return next_market_day(day)


def _recommendations_for_rec_date(rec_date: str) -> list[dict]:
    from stock.backtest import get_recommendations_by_date

    try:
        d = date.fromisoformat(rec_date[:10])
    except Exception:
        return []
    rows = get_recommendations_by_date(d, include_held=True)
    out = []
    for row in rows:
        code = _norm_stk_cd(str(row.get("code") or row.get("stock_code") or ""))
        if code:
            out.append({**row, "code": code})
    return out


def build_recommended_sell_watchlist(rec_date: str) -> dict[str, dict]:
    """Return prior 15:00 recommendations keyed by six-digit code."""
    return {row["code"]: row for row in _recommendations_for_rec_date(rec_date)}


def _remember_order_id(
    state: dict,
    *,
    rec_date: str,
    code: str,
    order_id: str,
    status: str,
    seen_at: datetime,
    source: str,
) -> bool:
    if not order_id:
        return False
    sym = _symbol_block(state, rec_date, code)
    order_ids = sym.setdefault("orderIds", [])
    is_new = order_id not in order_ids
    if is_new:
        order_ids.append(order_id)
        sym["capturedAt"] = seen_at.isoformat(timespec="seconds")
        sym["capturedSource"] = source
    sym["status"] = status
    sym["lastSeenAt"] = seen_at.isoformat(timespec="seconds")
    return is_new


def _record_order_detail_if_filled(
    *,
    rec_date: str,
    order: dict,
    stock_name: str = "",
    allowed_sides: set[str] | None = None,
) -> bool:
    order_id = str(order.get("orderId") or "")
    code = _norm_stk_cd(str(order.get("symbol") or ""))
    side = str(order.get("side") or "").upper()
    allowed = allowed_sides or {"SELL"}
    if not order_id or not code or side not in allowed:
        return False

    execution = order.get("execution") or {}
    filled_qty = _decimal_to_int(execution.get("filledQuantity"))
    avg_price = _decimal_to_float(execution.get("averageFilledPrice"))
    if filled_qty <= 0 or avg_price <= 0:
        return False

    filled_at = (
        execution.get("filledAt")
        or order.get("orderedAt")
        or _now_kst().isoformat(timespec="seconds")
    )
    record_execution(
        {
            "rec_date": rec_date,
            "order_id": order_id,
            "trace_status": str(order.get("status") or "FILLED"),
            "source": "toss_order_detail",
            "account": "",
            "code": code,
            "name": stock_name,
            "side": side,
            "qty": filled_qty,
            "price": avg_price,
            "fee": _decimal_to_float(execution.get("commission")),
            "tax": _decimal_to_float(execution.get("tax")),
            "executed_at": str(filled_at),
            "memo": f"Toss orderId official {side} execution",
            "raw_json": order,
        }
    )
    return True


def backfill_closed_recommended_sell_orders(
    rec_date: str,
    *,
    trade_date: date | str | None = None,
    now: datetime | None = None,
) -> dict:
    """
    Query Toss CLOSED orders for the recommendation symbols and record filled BUY/SELL executions.
    This repairs cases where a market order was filled before the OPEN poll saw its orderId.
    """
    from stock import toss_api as toss

    rec_date = str(rec_date or "")[:10]
    now = now or _now_kst()
    if now.tzinfo is None:
        now = now.replace(tzinfo=_KST)
    if not toss.is_configured():
        return {"rec_date": rec_date, "skipped": "toss_not_configured", "captured": 0, "updated": 0}

    watchlist = build_recommended_sell_watchlist(rec_date)
    if not watchlist:
        return {"rec_date": rec_date, "watching": 0, "captured": 0, "updated": 0}

    if trade_date is None:
        try:
            trade_day = _next_market_day(date.fromisoformat(rec_date))
        except Exception:
            trade_day = now.date()
    elif isinstance(trade_date, date):
        trade_day = trade_date
    else:
        trade_day = date.fromisoformat(str(trade_date)[:10])

    state = _load_state()
    captured = 0
    updated = 0
    errors: list[str] = []
    unsupported = False

    for code, row in watchlist.items():
        sym = _symbol_block(state, rec_date, code)
        try:
            orders = toss.get_closed_orders(
                symbol=code,
                from_date=rec_date,
                to_date=trade_day,
                limit=100,
            )
            sym["closedQueryAt"] = now.isoformat(timespec="seconds")
            sym["closedQueryFromDate"] = rec_date
            sym["closedQueryDate"] = trade_day.isoformat()
        except Exception as e:
            code_s = str(getattr(e, "code", "") or "")
            msg = str(e)
            if "closed-not-supported" in code_s or "closed-not-supported" in msg:
                unsupported = True
                sym["closedQueryStatus"] = "unsupported"
                sym["reason"] = "Toss CLOSED order query is not supported by the current API response."
            else:
                sym["closedQueryStatus"] = "error"
                sym["reason"] = f"Toss CLOSED order query failed: {msg[:160]}"
            errors.append(f"{code}:{code_s or type(e).__name__}")
            continue

        for order in orders:
            order_code = _norm_stk_cd(str(order.get("symbol") or ""))
            side = str(order.get("side") or "").upper()
            if order_code != code or side not in {"BUY", "SELL"}:
                continue
            execution = order.get("execution") or {}
            if _decimal_to_int(execution.get("filledQuantity")) <= 0 or _decimal_to_float(execution.get("averageFilledPrice")) <= 0:
                continue
            order_id = str(order.get("orderId") or "")
            if _remember_order_id(
                state,
                rec_date=rec_date,
                code=code,
                order_id=order_id,
                status=f"{side}_ORDER_ID_CAPTURED_CLOSED",
                seen_at=now,
                source="closed_orders",
            ):
                captured += 1
            detail = order
            if order_id:
                try:
                    detail = toss.get_order(order_id) or order
                except Exception as e:
                    logger.warning("Toss closed order detail failed (%s %s): %s", code, order_id[:8], e)
            if _record_order_detail_if_filled(
                rec_date=rec_date,
                order=detail,
                stock_name=row.get("name", ""),
                allowed_sides={"BUY", "SELL"},
            ):
                _symbol_block(state, rec_date, code)["status"] = f"OFFICIAL_{side}_EXECUTION_RECORDED"
                _symbol_block(state, rec_date, code)["lastDetailAt"] = now.isoformat(timespec="seconds")
                updated += 1

    _save_state(state)
    if errors:
        logger.warning("Toss CLOSED order backfill issues rec_date=%s: %s", rec_date, ",".join(errors))
    return {
        "rec_date": rec_date,
        "trade_date": trade_day.isoformat(),
        "watching": len(watchlist),
        "captured": captured,
        "updated": updated,
        "errors": errors,
        "closed_query_unsupported": unsupported,
    }


def poll_recommended_sell_orders(now: datetime | None = None) -> dict:
    """
    Poll Toss OPEN orders and track only SELL orderIds for prior recommendation symbols.
    This is read-only. It never places, modifies, or cancels orders.
    """
    from stock import toss_api as toss

    now = now or _now_kst()
    if now.tzinfo is None:
        now = now.replace(tzinfo=_KST)
    if not is_market_day(now):
        return {"skipped": "not_market_day"}
    if not toss.is_configured():
        return {"skipped": "toss_not_configured"}

    rec_date = _previous_market_day(now.date()).isoformat()
    watchlist = build_recommended_sell_watchlist(rec_date)
    if not watchlist:
        return {"rec_date": rec_date, "watching": 0, "captured": 0, "updated": 0}

    state = _load_state()
    for code in watchlist:
        _symbol_block(state, rec_date, code)

    captured = 0
    updated = 0

    open_orders = toss.get_open_orders()
    for order in open_orders:
        code = _norm_stk_cd(str(order.get("symbol") or ""))
        if code not in watchlist or str(order.get("side") or "").upper() != "SELL":
            continue
        order_id = str(order.get("orderId") or "")
        if not order_id:
            continue
        if _remember_order_id(
            state,
            rec_date=rec_date,
            code=code,
            order_id=order_id,
            status="ORDER_ID_CAPTURED",
            seen_at=now,
            source="open_orders",
        ):
            captured += 1
        sym = _symbol_block(state, rec_date, code)
        sym["lastSeenOpenAt"] = now.isoformat(timespec="seconds")
        if _record_order_detail_if_filled(rec_date=rec_date, order=order, stock_name=watchlist[code].get("name", "")):
            sym["status"] = "OFFICIAL_EXECUTION_RECORDED"
            updated += 1

    # Continue following already captured orderIds after they leave OPEN list.
    for code, row in watchlist.items():
        sym = _symbol_block(state, rec_date, code)
        for order_id in list(sym.get("orderIds") or []):
            try:
                detail = toss.get_order(order_id)
            except Exception as e:
                logger.warning("Toss order detail failed (%s %s): %s", code, order_id[:8], e)
                continue
            if _record_order_detail_if_filled(rec_date=rec_date, order=detail, stock_name=row.get("name", "")):
                sym["status"] = "OFFICIAL_EXECUTION_RECORDED"
                sym["lastDetailAt"] = now.isoformat(timespec="seconds")
                updated += 1

    _save_state(state)
    closed_result = backfill_closed_recommended_sell_orders(rec_date, trade_date=now.date(), now=now)
    return {
        "rec_date": rec_date,
        "watching": len(watchlist),
        "open_orders": len(open_orders),
        "captured": captured,
        "updated": updated,
        "closed_captured": closed_result.get("captured", 0),
        "closed_updated": closed_result.get("updated", 0),
        "closed_skipped": closed_result.get("skipped", ""),
        "closed_query_unsupported": closed_result.get("closed_query_unsupported", False),
    }


def mark_auto_trace_failures_for_rec_date(rec_date: str) -> list[dict]:
    """
    Mark recommendation symbols without official/manual sell execution as trace failures.
    No synthetic execution row is created.
    """
    rec_date = str(rec_date or "")[:10]
    try:
        backfill_result = backfill_closed_recommended_sell_orders(rec_date)
    except Exception as e:
        logger.warning("AUTO_TRACE_FAILED 전 CLOSED 주문 백필 실패 (%s): %s", rec_date, e)
        backfill_result = {"errors": [type(e).__name__]}

    watchlist = build_recommended_sell_watchlist(rec_date)
    state = _load_state()
    failures: list[dict] = []
    now_s = _now_kst().isoformat(timespec="seconds")
    if backfill_result.get("skipped") == "toss_not_configured":
        fail_reason = "Toss API is not configured; orderId lookup could not run."
    elif backfill_result.get("closed_query_unsupported"):
        fail_reason = "No OPEN orderId captured and Toss CLOSED order query is unsupported."
    elif backfill_result.get("errors"):
        fail_reason = "No orderId captured; Toss CLOSED order query had errors."
    else:
        fail_reason = "No Toss SELL orderId captured in OPEN or CLOSED orders before noon feedback."
    for code, row in watchlist.items():
        existing = get_sell_execution_for_recommendation(rec_date, code)
        if existing:
            continue
        sym = _symbol_block(state, rec_date, code)
        sym["status"] = "AUTO_TRACE_FAILED"
        sym["lastFailedAt"] = now_s
        if not sym.get("failedAt"):
            sym["failedAt"] = now_s
        sym["reason"] = fail_reason
        failures.append(
            {
                "rec_date": rec_date,
                "code": code,
                "name": row.get("name", ""),
                "market_tag": row.get("market_tag", "[KRX]"),
                "reason": sym.get("reason", ""),
            }
        )
    _save_state(state)
    if failures:
        logger.error("AUTO_TRACE_FAILED rec_date=%s count=%d symbols=%s", rec_date, len(failures), ",".join(f["code"] for f in failures))
    return failures


def get_manual_sell_candidates(trade_date: date | None = None) -> list[dict]:
    """AUTO_TRACE_FAILED recommendations for concise /sell number input."""
    trade_day = trade_date or _now_kst().date()
    rec_date = _previous_market_day(trade_day).isoformat()
    rows = _recommendations_for_rec_date(rec_date)
    out: list[dict] = []
    for row in rows:
        code = _norm_stk_cd(str(row.get("code") or row.get("stock_code") or ""))
        if not code:
            continue
        if get_sell_execution_for_recommendation(rec_date, code):
            continue
        state = get_trace_state_for_symbol(rec_date, code)
        if state.get("status") == "AUTO_TRACE_FAILED":
            out.append({**row, "code": code, "stock_code": code, "rec_date": rec_date})
    return out


def get_trace_state_for_symbol(rec_date: str, stock_code: str) -> dict:
    state = _load_state()
    block = (((state.get("recs") or {}).get(str(rec_date)[:10]) or {}).get("symbols") or {})
    return dict(block.get(_norm_stk_cd(stock_code)) or {})
