from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta
from typing import Iterable
from zoneinfo import ZoneInfo

from stock.data import _norm_stk_cd
from stock.trade_review import (
    estimated_domestic_costs,
    get_execution_by_order_id,
    get_sell_execution_for_recommendation,
    upsert_execution,
)

logger = logging.getLogger("sori.stock.toss_order_tracker")

_KST = ZoneInfo("Asia/Seoul")


class TossExecutionSyncError(RuntimeError):
    """정오 피드백을 중단하고 재시도해야 하는 토스 체결 조회 실패."""


def _decimal(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(str(value).replace(",", ""))
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _parse_kst(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_KST)
    return parsed.astimezone(_KST)


def _next_market_day(day: date) -> date:
    from stock.backtest import next_market_day

    return next_market_day(day)


def _recommendations_for_rec_date(rec_date: str) -> list[dict]:
    from stock.backtest import get_recommendations_by_date
    from scheduler.state import load_daily_recommendations

    try:
        day = date.fromisoformat(str(rec_date or "")[:10])
    except ValueError:
        return []
    store = load_daily_recommendations()
    block = store.get(day.isoformat())
    source_rows = (block or {}).get("items") if isinstance(block, dict) else None
    if source_rows is None:
        source_rows = get_recommendations_by_date(day)
    out: list[dict] = []
    for row in source_rows or []:
        code = _norm_stk_cd(str(row.get("code") or row.get("stock_code") or ""))
        if code:
            trading_hours = row.get("trading_hours") if isinstance(row.get("trading_hours"), dict) else {}
            market_tag = str(row.get("market_tag") or row.get("mixed_v2_market") or "")
            if not market_tag:
                market_tag = "[NXT]" if trading_hours.get("nxt") else "[KRX]"
            out.append(
                {
                    **row,
                    "code": code,
                    "name": str(row.get("name") or row.get("stock_name") or code),
                    "market_tag": market_tag,
                }
            )
    return out


def build_recommended_sell_watchlist(rec_date: str) -> dict[str, dict]:
    return {row["code"]: row for row in _recommendations_for_rec_date(rec_date)}


def _load_account_commissions(toss) -> list[dict]:
    try:
        return toss.get_commissions()
    except Exception as exc:
        logger.warning("토스 계좌 수수료율 조회 실패 — 공식 국내 기본값 사용: %s", exc)
    return []


def _account_commission_rate(commissions: list[dict], filled_at: object) -> float | None:
    trade_dt = _parse_kst(filled_at)
    if trade_dt is None:
        return None
    applicable: list[tuple[date, float]] = []
    for row in commissions:
        if str(row.get("marketCountry") or "").upper() != "KR":
            continue
        rate = _decimal(row.get("commissionRate"))
        if rate is None or rate < 0:
            continue
        try:
            start = date.fromisoformat(row["startDate"]) if row.get("startDate") else date.min
            end = date.fromisoformat(row["endDate"]) if row.get("endDate") else date.max
        except (TypeError, ValueError):
            continue
        if start <= trade_dt.date() <= end:
            # 공식 소수 비율을 그대로 사용한다 (0.00015 = 0.015%).
            applicable.append((start, rate))
    if applicable:
        return max(applicable, key=lambda item: item[0])[1]
    return None


def _candidate_for_order(
    order: dict,
    *,
    rec_days: list[date],
    watchlists: dict[str, dict[str, dict]],
) -> tuple[str, dict] | None:
    code = _norm_stk_cd(str(order.get("symbol") or ""))
    side = str(order.get("side") or "").upper()
    execution = order.get("execution") or {}
    filled_at = _parse_kst(execution.get("filledAt") or order.get("orderedAt"))
    if not code or side not in {"BUY", "SELL"} or filled_at is None:
        return None

    for rec_day in rec_days:
        rec_key = rec_day.isoformat()
        row = watchlists.get(rec_key, {}).get(code)
        if not row:
            continue
        if side == "BUY":
            start = datetime.combine(rec_day, time(15, 0), tzinfo=_KST)
            end = datetime.combine(rec_day + timedelta(days=1), time.min, tzinfo=_KST)
        else:
            eval_day = _next_market_day(rec_day)
            start = datetime.combine(eval_day, time.min, tzinfo=_KST)
            end = start + timedelta(days=1)
        if start <= filled_at < end:
            return rec_key, row
    return None


def _complete_order_costs(
    toss,
    order: dict,
    *,
    market_tag: str,
    commissions: list[dict],
) -> tuple[dict, float, float]:
    detail = order
    execution = detail.get("execution") or {}
    fee = _decimal(execution.get("commission"))
    tax = _decimal(execution.get("tax"))
    side = str(detail.get("side") or "").upper()
    need_detail = fee is None or fee <= 0 or (side == "SELL" and (tax is None or tax <= 0))
    order_id = str(detail.get("orderId") or "")
    if need_detail and order_id:
        try:
            fetched = toss.get_order(order_id)
            if isinstance(fetched, dict) and fetched:
                detail = fetched
                execution = detail.get("execution") or {}
                fee = _decimal(execution.get("commission"))
                tax = _decimal(execution.get("tax"))
        except Exception as exc:
            logger.warning("토스 주문 비용 상세 조회 실패 (%s): %s", order_id[:8], exc)

    qty = int(_decimal(execution.get("filledQuantity")) or 0)
    price = _decimal(execution.get("averageFilledPrice")) or 0.0
    fallback_fee, fallback_tax = estimated_domestic_costs(
        gross_amount=price * qty,
        side=side,
        market_tag=market_tag,
        trade_date=execution.get("filledAt") or detail.get("orderedAt"),
        commission_rate=(
            None if "NXT" in market_tag.upper() else _account_commission_rate(
                commissions, execution.get("filledAt") or detail.get("orderedAt")
            )
        ),
    )
    return detail, float(fee if fee is not None and fee > 0 else fallback_fee), float(
        tax if tax is not None and tax > 0 else fallback_tax
    )


def sync_toss_executions_for_rec_dates(
    rec_dates: Iterable[str | date],
    *,
    through_date: date | str | None = None,
) -> dict:
    """추천일들의 실제 체결을 종료 주문 목록 한 번으로 읽어 DB에 반영한다."""
    from stock import toss_api as toss

    if not toss.is_configured():
        raise TossExecutionSyncError("토스 API 설정이 없어 실제 체결을 확인할 수 없습니다.")

    days: list[date] = []
    for value in rec_dates:
        try:
            day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
        except ValueError:
            continue
        if day not in days:
            days.append(day)
    days.sort()
    watchlists = {day.isoformat(): build_recommended_sell_watchlist(day.isoformat()) for day in days}
    days = [day for day in days if watchlists.get(day.isoformat())]
    if not days:
        return {"recommendation_days": 0, "orders": 0, "matched": 0, "changed": 0}

    if isinstance(through_date, date):
        query_end = through_date
    elif through_date:
        query_end = date.fromisoformat(str(through_date)[:10])
    else:
        query_end = max(_next_market_day(day) for day in days)

    try:
        orders = toss.get_closed_orders(from_date=days[0], to_date=query_end, limit=100)
    except Exception as exc:
        raise TossExecutionSyncError(f"토스 종료 주문 조회 실패: {exc}") from exc

    commissions = _load_account_commissions(toss)
    matched = 0
    changed = 0
    for order in orders:
        if not isinstance(order, dict):
            continue
        candidate = _candidate_for_order(order, rec_days=days, watchlists=watchlists)
        if candidate is None:
            continue
        rec_date, rec = candidate
        execution = order.get("execution") or {}
        qty = int(_decimal(execution.get("filledQuantity")) or 0)
        price = _decimal(execution.get("averageFilledPrice")) or 0.0
        if qty <= 0 or price <= 0:
            continue

        order_id = str(order.get("orderId") or "")
        side = str(order.get("side") or "").upper()
        previous = get_execution_by_order_id(order_id, str(order.get("symbol") or ""), side)
        if (
            previous
            and previous.get("rec_date") == rec_date
            and previous.get("source") == "toss"
        ):
            matched += 1
            continue

        detail, fee, tax = _complete_order_costs(
            toss,
            order,
            market_tag=str(rec.get("market_tag") or "[KRX]"),
            commissions=commissions,
        )
        execution = detail.get("execution") or {}
        row_id, row_changed = upsert_execution(
            {
                "rec_date": rec_date,
                "order_id": str(detail.get("orderId") or order.get("orderId") or ""),
                "source": "toss",
                "code": _norm_stk_cd(str(detail.get("symbol") or order.get("symbol") or "")),
                "name": str(rec.get("name") or ""),
                "side": str(detail.get("side") or order.get("side") or "").upper(),
                "qty": int(_decimal(execution.get("filledQuantity")) or qty),
                "price": _decimal(execution.get("averageFilledPrice")) or price,
                "fee": fee,
                "tax": tax,
                "executed_at": str(
                    execution.get("filledAt")
                    or detail.get("orderedAt")
                    or order.get("orderedAt")
                    or datetime.now(tz=_KST).isoformat(timespec="seconds")
                ),
            }
        )
        matched += 1
        changed += int(row_changed)
        logger.debug("토스 체결 반영 row=%s changed=%s", row_id, row_changed)

    return {
        "recommendation_days": len(days),
        "orders": len(orders),
        "matched": matched,
        "changed": changed,
    }


def sync_toss_executions_for_rec_date(
    rec_date: str,
    *,
    trade_date: date | str | None = None,
) -> dict:
    return sync_toss_executions_for_rec_dates([rec_date], through_date=trade_date)


def get_manual_sell_candidates(trade_date: date | None = None) -> list[dict]:
    """직전 추천 중 공식·수동 매도 체결이 없는 종목만 반환한다."""
    from stock.backtest import previous_market_day

    trade_day = trade_date or datetime.now(tz=_KST).date()
    rec_date = previous_market_day(trade_day).isoformat()
    out: list[dict] = []
    for row in _recommendations_for_rec_date(rec_date):
        code = row["code"]
        if not get_sell_execution_for_recommendation(rec_date, code):
            out.append({**row, "stock_code": code, "rec_date": rec_date})
    return out
