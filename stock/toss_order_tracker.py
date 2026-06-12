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


def _recommendations_for_rec_date(rec_date: str) -> list[dict]:
    from stock.backtest import get_recommendations_by_date

    try:
        d = date.fromisoformat(rec_date[:10])
    except Exception:
        return []
    rows = get_recommendations_by_date(d)
    out = []
    for row in rows:
        code = _norm_stk_cd(str(row.get("code") or row.get("stock_code") or ""))
        if code:
            out.append({**row, "code": code})
    return out


def build_recommended_sell_watchlist(rec_date: str) -> dict[str, dict]:
    """Return prior 15:00 recommendations keyed by six-digit code."""
    return {row["code"]: row for row in _recommendations_for_rec_date(rec_date)}


def _record_order_detail_if_filled(
    *,
    rec_date: str,
    order: dict,
    stock_name: str = "",
) -> bool:
    order_id = str(order.get("orderId") or "")
    code = _norm_stk_cd(str(order.get("symbol") or ""))
    side = str(order.get("side") or "").upper()
    if not order_id or not code or side != "SELL":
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
            "side": "SELL",
            "qty": filled_qty,
            "price": avg_price,
            "fee": _decimal_to_float(execution.get("commission")),
            "tax": _decimal_to_float(execution.get("tax")),
            "executed_at": str(filled_at),
            "memo": "Toss orderId official execution",
            "raw_json": order,
        }
    )
    return True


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
        sym = _symbol_block(state, rec_date, code)
        if order_id not in sym.setdefault("orderIds", []):
            sym["orderIds"].append(order_id)
            sym["status"] = "ORDER_ID_CAPTURED"
            sym["capturedAt"] = now.isoformat(timespec="seconds")
            captured += 1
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
    return {
        "rec_date": rec_date,
        "watching": len(watchlist),
        "open_orders": len(open_orders),
        "captured": captured,
        "updated": updated,
    }


def mark_auto_trace_failures_for_rec_date(rec_date: str) -> list[dict]:
    """
    Mark recommendation symbols without official/manual sell execution as trace failures.
    No synthetic execution row is created.
    """
    rec_date = str(rec_date or "")[:10]
    watchlist = build_recommended_sell_watchlist(rec_date)
    state = _load_state()
    failures: list[dict] = []
    now_s = _now_kst().isoformat(timespec="seconds")
    for code, row in watchlist.items():
        existing = get_sell_execution_for_recommendation(rec_date, code)
        if existing:
            continue
        sym = _symbol_block(state, rec_date, code)
        if sym.get("status") != "AUTO_TRACE_FAILED":
            sym["status"] = "AUTO_TRACE_FAILED"
            sym["failedAt"] = now_s
            sym["reason"] = "No Toss SELL orderId captured before noon feedback."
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


def get_trace_state_for_symbol(rec_date: str, stock_code: str) -> dict:
    state = _load_state()
    block = (((state.get("recs") or {}).get(str(rec_date)[:10]) or {}).get("symbols") or {})
    return dict(block.get(_norm_stk_cd(stock_code)) or {})
