"""Persist and evaluate unsent V3 shadow picks beside operational V2 picks."""

from __future__ import annotations

import json
import logging
import math
import os
import statistics
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

import pytz

from stock.data import _norm_stk_cd
from stock.trade_review import estimated_domestic_net_return_pct


logger = logging.getLogger("sori.stock.v3_shadow_tracker")

_KST = pytz.timezone("Asia/Seoul")
_DEFAULT_PATH = Path(__file__).parent.parent / "data" / "v3_shadow_history.json"
_FORMAT_VERSION = "sori_v3_shadow_history_v1"
_WRITE_LOCK = threading.Lock()


def _path(path: str | Path | None = None) -> Path:
    configured = os.getenv("SORI_V3_SHADOW_PATH")
    return Path(path or configured or _DEFAULT_PATH)


def _now_iso(now: datetime | None = None) -> str:
    current = now or datetime.now(tz=_KST)
    if current.tzinfo is None:
        current = _KST.localize(current)
    return current.astimezone(_KST).isoformat(timespec="seconds")


def _float(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _text_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return list(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))


def load_v3_shadow_history(path: str | Path | None = None) -> dict:
    source = _path(path)
    if not source.exists():
        return {"format_version": _FORMAT_VERSION, "days": {}}
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("V3 shadow history load failed: %s", exc)
        return {"format_version": _FORMAT_VERSION, "days": {}}
    if payload.get("format_version") != _FORMAT_VERSION or not isinstance(payload.get("days"), dict):
        logger.warning("V3 shadow history format mismatch: %s", source)
        return {"format_version": _FORMAT_VERSION, "days": {}}
    for day in payload["days"].values():
        if not isinstance(day, dict):
            continue
        if "v2_selected" not in day and "v2_approved" in day:
            day["v2_selected"] = day.pop("v2_approved")
        if "selected_at" not in day and "approved_at" in day:
            day["selected_at"] = day.pop("approved_at")
    return payload


def _save_v3_shadow_history(payload: dict, path: str | Path | None = None) -> Path:
    output = _path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(payload)
    payload["format_version"] = _FORMAT_VERSION
    payload["updated_at"] = _now_iso()
    temporary = output.with_name(f"{output.name}.tmp")
    with _WRITE_LOCK:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(temporary, output)
    return output


def _market_tag(item: dict) -> str:
    direct = str(item.get("mixed_v2_market") or item.get("market_tag") or "").upper()
    if direct in {"[NXT]", "NXT"}:
        return "[NXT]"
    if direct in {"[KRX]", "KRX"}:
        return "[KRX]"
    hours = item.get("trading_hours") or {}
    return "[NXT]" if isinstance(hours, dict) and bool(hours.get("nxt")) else "[KRX]"


def _compact_pick(item: dict) -> dict:
    code = _norm_stk_cd(str(item.get("stock_code") or item.get("code") or ""))
    entry = _float(
        item.get("entry_price_locked")
        or item.get("current_price")
        or item.get("close_price")
        or item.get("entry_close")
    )
    axes = item.get("v3_axes") if isinstance(item.get("v3_axes"), dict) else {}
    return {
        "stock_code": code,
        "name": str(item.get("name") or item.get("stock_name") or code),
        "theme": str(item.get("theme") or ""),
        "entry_price": entry,
        "market_tag": _market_tag(item),
        "bucket": str(item.get("bucket") or item.get("two_way_bucket") or ""),
        "v3_tier": str(item.get("v3_tier") or ""),
        "v3_score": _float(item.get("v3_score")),
        "v3_axes": {str(key): _float(value) for key, value in axes.items()},
        "selection_reason": str(
            item.get("v3_selection_reason") or item.get("main_selection_reason") or ""
        ),
        "stock_diff": _float(item.get("stock_diff")),
        "trading_value": int(_float(item.get("trading_value"))),
        "volume_ratio20": _float(item.get("volume_ratio20")),
        "rsi": _float(item.get("rsi") or item.get("rsi14"), 50.0),
        "return_5d_pct": _float(item["return_5d_pct"]) if item.get("return_5d_pct") is not None else None,
        "return_20d_pct": _float(item["return_20d_pct"]) if item.get("return_20d_pct") is not None else None,
        "close_position_pct": _float(item["close_position_pct"]) if item.get("close_position_pct") is not None else None,
        "candidate_source": str(item.get("candidate_source") or ""),
        "inv_foreign": int(_float(item["inv_foreign"])) if item.get("inv_foreign") is not None else None,
        "inv_inst": int(_float(item["inv_inst"])) if item.get("inv_inst") is not None else None,
        "inv_indiv": int(_float(item["inv_indiv"])) if item.get("inv_indiv") is not None else None,
        "investor_flow_source": str(item.get("investor_flow_source") or ""),
        "investor_flow": {key: value for key, value in (item.get("investor_flow") or {}).items()
                          if key in {"date", "updated_at", "received_at", "status", "market_scope", "unit", "period_days", "update_time_basis"}},
        "program_net": int(_float(item["program_net"])) if item.get("program_net") is not None else None,
        "program_ratio": _float(item["program_ratio"]) if item.get("program_ratio") is not None else None,
        "program_flow": {key: value for key, value in (item.get("program_flow") or {}).items()
                         if key in {"date", "source", "updated_at", "received_at", "market_scope", "amount_unit", "quantity_unit"}},
        "history_market_scope": item.get("candidate_history_market_scope"),
        "collection_started_at": item.get("candidate_collection_started_at"),
        "collection_completed_at": item.get("candidate_collection_completed_at"),
        "risk_warnings": _text_list(item.get("risk_warnings")),
        "hard_block_reasons": _text_list(item.get("v3_hard_block_reasons")),
    }


def _compact_variant(variant: dict) -> dict:
    return {
        "policy": dict(variant.get("policy") or {}),
        "candidate_count": int(variant.get("candidate_count") or 0),
        "minimum_pick_satisfied": bool(variant.get("minimum_pick_satisfied")),
        "data_unavailable": bool(variant.get("data_unavailable")),
        "selected": [_compact_pick(item) for item in (variant.get("selected") or [])],
    }


def record_v3_shadow_screen(
    rec_date_iso: str,
    *,
    v2_screened: list[dict],
    v3_variants: dict[str, dict],
    path: str | Path | None = None,
    now: datetime | None = None,
) -> Path:
    """Upsert the same-day algorithm outputs. Sends no DM."""
    date.fromisoformat(str(rec_date_iso)[:10])
    payload = load_v3_shadow_history(path)
    days = payload.setdefault("days", {})
    previous = days.get(rec_date_iso) if isinstance(days.get(rec_date_iso), dict) else {}
    day = {
        **previous,
        "rec_date": rec_date_iso,
        "screened_at": _now_iso(now),
        "production_engine": "mixed_v2",
        "v2_screened": [_compact_pick(item) for item in (v2_screened or [])],
        "v3_variants": {
            str(name): _compact_variant(variant)
            for name, variant in (v3_variants or {}).items()
            if isinstance(variant, dict)
        },
    }
    day.pop("evaluation", None)
    days[rec_date_iso] = day
    return _save_v3_shadow_history(payload, path)


def record_v3_shadow_data_unavailable(
    rec_date_iso: str,
    *,
    reason: str,
    path: str | Path | None = None,
    now: datetime | None = None,
) -> Path:
    """Record a market-data outage instead of fabricating the mandatory pick."""
    date.fromisoformat(str(rec_date_iso)[:10])
    payload = load_v3_shadow_history(path)
    payload.setdefault("days", {})[rec_date_iso] = {
        "rec_date": rec_date_iso,
        "screened_at": _now_iso(now),
        "production_engine": "mixed_v2",
        "data_unavailable": True,
        "data_unavailable_reason": str(reason or "후보 데이터 없음"),
        "v2_screened": [],
        "v3_variants": {},
    }
    return _save_v3_shadow_history(payload, path)


def record_v3_shadow_selected(
    rec_date_iso: str,
    selected_items: list[dict],
    *,
    path: str | Path | None = None,
    now: datetime | None = None,
) -> Path:
    """Attach the exact V2 items stored and delivered as recommendations."""
    date.fromisoformat(str(rec_date_iso)[:10])
    payload = load_v3_shadow_history(path)
    days = payload.setdefault("days", {})
    day = days.get(rec_date_iso) if isinstance(days.get(rec_date_iso), dict) else {
        "rec_date": rec_date_iso,
        "production_engine": "mixed_v2",
        "v2_screened": [],
        "v3_variants": {},
    }
    day["selected_at"] = _now_iso(now)
    day["v2_selected"] = [_compact_pick(item) for item in (selected_items or [])]
    day.pop("evaluation", None)
    days[rec_date_iso] = day
    return _save_v3_shadow_history(payload, path)


def _default_first_price_loader(stock_code: str, eval_date: date, market_tag: str) -> dict | None:
    from stock.backtest import _get_t1_intraday_window

    window = _get_t1_intraday_window(stock_code, eval_date, market_tag=market_tag)
    if not window:
        return None
    return {
        "first_price": _float(window.get("start_price")),
        "source": str(window.get("source_note") or "1분봉"),
        "window": str(window.get("eval_window") or ("08:00~08:10" if market_tag == "[NXT]" else "09:00~09:10")),
    }


def _evaluate_pick(
    pick: dict,
    eval_date: date,
    *,
    friction_pct: float | None,
    price_loader: Callable[[str, date, str], dict | None],
) -> dict:
    result = dict(pick)
    entry = _float(pick.get("entry_price"))
    if entry <= 0:
        result.update({"evaluation_status": "missing_entry", "gross_return_pct": None, "net_return_pct": None})
        return result
    try:
        loaded = price_loader(
            str(pick.get("stock_code") or ""),
            eval_date,
            str(pick.get("market_tag") or "[KRX]"),
        )
    except Exception as exc:
        logger.info("V3 shadow first-price load failed (%s): %s", pick.get("stock_code"), exc)
        loaded = None
    first_price = _float((loaded or {}).get("first_price"))
    if first_price <= 0:
        result.update({"evaluation_status": "pending_price", "gross_return_pct": None, "net_return_pct": None})
        return result
    gross = (first_price - entry) / entry * 100.0
    anomaly = abs(gross) > 30.0
    net_return = (
        gross - float(friction_pct)
        if friction_pct is not None
        else estimated_domestic_net_return_pct(
            gross,
            market_tag=pick.get("market_tag") or "[KRX]",
            trade_date=eval_date,
        )
    )
    result.update(
        {
            "evaluation_status": "price_anomaly" if anomaly else "evaluated",
            "eval_date": eval_date.isoformat(),
            "first_price": round(first_price, 4),
            "price_source": str((loaded or {}).get("source") or ""),
            "eval_window": str((loaded or {}).get("window") or ""),
            "gross_return_pct": round(gross, 4),
            "net_return_pct": None if anomaly else round(net_return, 4),
        }
    )
    return result


def _group_evaluation(picks: list[dict], evaluated_picks: list[dict]) -> dict:
    values = [
        _float(item.get("net_return_pct"))
        for item in evaluated_picks
        if item.get("evaluation_status") == "evaluated"
    ]
    return {
        "selection_count": len(picks),
        "evaluated_count": len(values),
        "pending_count": sum(item.get("evaluation_status") == "pending_price" for item in evaluated_picks),
        "anomaly_count": sum(item.get("evaluation_status") == "price_anomaly" for item in evaluated_picks),
        "avg_net_return_pct": round(sum(values) / len(values), 4) if values else None,
        "median_net_return_pct": round(statistics.median(values), 4) if values else None,
        "win_rate_pct": round(sum(value > 0 for value in values) / len(values) * 100.0, 2) if values else None,
        "picks": evaluated_picks,
    }


def evaluate_v3_shadow_day(
    rec_date_iso: str,
    *,
    path: str | Path | None = None,
    as_of: date | None = None,
    friction_pct: float | None = None,
    price_loader: Callable[[str, date, str], dict | None] | None = None,
) -> dict | None:
    """Evaluate V2/V3 picks at the next trading day's first one-minute price."""
    from stock.backtest import next_market_day

    payload = load_v3_shadow_history(path)
    day = (payload.get("days") or {}).get(rec_date_iso)
    if not isinstance(day, dict):
        return None
    rec_date = date.fromisoformat(str(rec_date_iso)[:10])
    eval_date = next_market_day(rec_date)
    if eval_date > (as_of or datetime.now(tz=_KST).date()):
        return None
    source_loader = price_loader or _default_first_price_loader
    price_cache: dict[tuple[str, str], dict | None] = {}

    def loader(stock_code: str, target_date: date, market_tag: str) -> dict | None:
        cache_key = (stock_code, market_tag)
        if cache_key not in price_cache:
            price_cache[cache_key] = source_loader(stock_code, target_date, market_tag)
        return price_cache[cache_key]
    groups: dict[str, list[dict]] = {
        "v2_screened": list(day.get("v2_screened") or []),
        "v2_selected": list(day.get("v2_selected") or []),
    }
    for name, variant in (day.get("v3_variants") or {}).items():
        groups[f"v3_{name}"] = list((variant or {}).get("selected") or [])

    group_results: dict[str, dict] = {}
    for name, picks in groups.items():
        evaluated = [
            _evaluate_pick(
                pick,
                eval_date,
                friction_pct=friction_pct,
                price_loader=loader,
            )
            for pick in picks
        ]
        group_results[name] = _group_evaluation(picks, evaluated)

    nonempty = [result for result in group_results.values() if result["selection_count"] > 0]
    status = "complete" if nonempty and all(result["pending_count"] == 0 for result in nonempty) else "partial"
    evaluation = {
        "status": status,
        "evaluated_at": _now_iso(),
        "eval_date": eval_date.isoformat(),
        "cost_rule": (
            f"고정 비용 {float(friction_pct):.4f}% 비교 시나리오"
            if friction_pct is not None
            else "토스 국내주식 수수료와 매도세금"
        ),
        "groups": group_results,
    }
    day["evaluation"] = evaluation
    payload["days"][rec_date_iso] = day
    _save_v3_shadow_history(payload, path)
    return evaluation


def evaluate_pending_v3_shadow_days(
    *,
    path: str | Path | None = None,
    as_of: date | None = None,
    friction_pct: float | None = None,
    price_loader: Callable[[str, date, str], dict | None] | None = None,
) -> int:
    """Retry every due shadow day; missing minute data remains partial."""
    payload = load_v3_shadow_history(path)
    today = as_of or datetime.now(tz=_KST).date()
    updated = 0
    for rec_date_iso, day in sorted((payload.get("days") or {}).items()):
        if not isinstance(day, dict) or day.get("data_unavailable"):
            continue
        if ((day.get("evaluation") or {}).get("status") == "complete"):
            continue
        try:
            if date.fromisoformat(rec_date_iso) >= today:
                continue
        except ValueError:
            continue
        result = evaluate_v3_shadow_day(
            rec_date_iso,
            path=path,
            as_of=today,
            friction_pct=friction_pct,
            price_loader=price_loader,
        )
        if result is not None:
            updated += 1
    return updated


def _series_stats(values: list[float]) -> dict:
    if not values:
        return {
            "count": 0,
            "avg_pct": None,
            "median_pct": None,
            "win_rate_pct": None,
            "compound_return_pct": None,
            "max_drawdown_pct": None,
        }
    equity = 1.0
    peak = 1.0
    max_drawdown = 0.0
    for value in values:
        equity *= max(0.0, 1.0 + value / 100.0)
        peak = max(peak, equity)
        max_drawdown = min(max_drawdown, (equity / peak - 1.0) * 100.0)
    return {
        "count": len(values),
        "avg_pct": round(sum(values) / len(values), 4),
        "median_pct": round(statistics.median(values), 4),
        "win_rate_pct": round(sum(value > 0 for value in values) / len(values) * 100.0, 2),
        "compound_return_pct": round((equity - 1.0) * 100.0, 4),
        "max_drawdown_pct": round(max_drawdown, 4),
    }


def build_v3_shadow_comparison(
    *,
    path: str | Path | None = None,
    required_common_days: int = 20,
) -> dict:
    """Aggregate daily equal-weight returns and expose the 20-day decision gate."""
    payload = load_v3_shadow_history(path)
    daily_by_group: dict[str, list[tuple[str, float]]] = {}
    for rec_date_iso, day in sorted((payload.get("days") or {}).items()):
        groups = ((day or {}).get("evaluation") or {}).get("groups") or {}
        for name, result in groups.items():
            value = result.get("avg_net_return_pct") if isinstance(result, dict) else None
            if value is not None:
                daily_by_group.setdefault(str(name), []).append((rec_date_iso, _float(value)))

    stats = {
        name: _series_stats([value for _day, value in rows])
        for name, rows in daily_by_group.items()
    }
    selected_days = {day for day, _value in daily_by_group.get("v2_selected", [])}
    common_days: dict[str, int] = {}
    variant_names = sorted(name for name in daily_by_group if name.startswith("v3_"))
    for variant in variant_names:
        variant_days = {day for day, _value in daily_by_group.get(variant, [])}
        common_days[f"v2_selected_vs_{variant}"] = len(selected_days & variant_days)
    return {
        "recorded_days": len(payload.get("days") or {}),
        "required_common_days": int(required_common_days),
        "common_days": common_days,
        "ready_for_decision": bool(common_days) and min(common_days.values()) >= required_common_days,
        "groups": stats,
    }
