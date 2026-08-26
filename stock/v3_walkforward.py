"""Leakage-aware V3 daily-bar candidate generation and policy research.

The default production selector is deliberately not changed here.  This module
builds one broad candidate pool per historical day from data known at that
close, then chooses a V3 policy on train/validation dates and reports the held
out dates.  The next open is used only as the outcome.  ``stock.v3_engine``
adapts the research score to an opt-in shadow mode.
"""

from __future__ import annotations

import itertools
import json
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from stock.trade_review import estimated_domestic_net_return_pct


AXES = ("trend", "liquidity", "entry", "stability", "source")
SOURCE_PRIORITY = ("leader", "pullback", "cooldown", "large_value", "momentum")
SOURCE_LABELS = {
    "leader": "주도주",
    "pullback": "눌림목",
    "cooldown": "전일강세식힘",
    "large_value": "거래대금상위",
    "momentum": "모멘텀",
    "broad_fallback": "시장대표보강",
}


@dataclass(frozen=True)
class V3WalkforwardConfig:
    max_candidates: int = 45
    max_regular_picks: int = 3
    regular_pick_options: tuple[int, ...] = (1, 2, 3)
    minimum_daily_picks: int = 1
    friction_pct: float | None = None
    anomaly_abs_return_pct: float = 30.0
    weight_step: int = 20
    regular_thresholds: tuple[float, ...] = (60.0, 65.0, 70.0, 75.0, 80.0, 85.0)
    validation_shortlist: int = 25
    train_ratio: float = 0.60
    validation_ratio: float = 0.20
    regular_gain_min_pct: float | None = None
    regular_gain_max_pct: float | None = None


def _bounded(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, float(value)))


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _normalise_history(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    aliases = {str(column).lower(): column for column in df.columns}
    required = ("open", "high", "low", "close", "volume")
    if not all(name in aliases for name in required):
        return pd.DataFrame()
    out = df[[aliases[name] for name in required]].copy()
    out.columns = ["Open", "High", "Low", "Close", "Volume"]
    out.index = pd.to_datetime(out.index)
    out = out[~out.index.duplicated(keep="last")].sort_index()
    for column in out.columns:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    return out.dropna(subset=["Open", "High", "Low", "Close", "Volume"])


def _rsi(closes: pd.Series, period: int = 14) -> float:
    changes = closes.diff().dropna().tail(period)
    if len(changes) < period:
        return 50.0
    gains = changes.clip(lower=0).mean()
    losses = (-changes.clip(upper=0)).mean()
    if losses <= 0:
        return 100.0 if gains > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


def _atr_pct(frame: pd.DataFrame, period: int = 14) -> float:
    tail = frame.tail(period + 1)
    if len(tail) < 2:
        return 0.0
    prev_close = tail["Close"].shift(1)
    true_range = pd.concat(
        [
            tail["High"] - tail["Low"],
            (tail["High"] - prev_close).abs(),
            (tail["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    close = float(tail["Close"].iloc[-1])
    return float(true_range.tail(period).mean() / close * 100.0) if close > 0 else 0.0


def _pct(new: float, old: float) -> float:
    return (new - old) / old * 100.0 if old > 0 else 0.0


def _feature_row(code: str, frame: pd.DataFrame, position: int) -> dict | None:
    if position < 21 or position + 1 >= len(frame):
        return None
    history = frame.iloc[: position + 1]
    current = history.iloc[-1]
    previous = history.iloc[-2]
    before_previous = history.iloc[-3]
    next_bar = frame.iloc[position + 1]
    close = float(current["Close"])
    previous_close = float(previous["Close"])
    if close <= 0 or previous_close <= 0:
        return None

    day_gain = _pct(close, previous_close)
    previous_gain = _pct(previous_close, float(before_previous["Close"]))
    avg_volume20 = float(history["Volume"].iloc[-21:-1].mean())
    volume_ratio20 = float(current["Volume"]) / avg_volume20 if avg_volume20 > 0 else 0.0
    trading_value = close * float(current["Volume"])
    ma5 = float(history["Close"].tail(5).mean())
    ma20 = float(history["Close"].tail(20).mean())
    ma60 = float(history["Close"].tail(60).mean()) if len(history) >= 60 else ma20
    high20 = float(history["High"].tail(20).max())
    near_high = (high20 - close) / high20 * 100.0 if high20 > 0 else 0.0
    day_range = float(current["High"] - current["Low"])
    close_position = (
        (close - float(current["Low"])) / day_range * 100.0 if day_range > 0 else 50.0
    )
    return_5d = _pct(close, float(history["Close"].iloc[-6])) if len(history) >= 6 else 0.0
    return_20d = _pct(close, float(history["Close"].iloc[-21]))
    next_open = float(next_bar["Open"])
    next_open_return = _pct(next_open, close)
    row_date = pd.Timestamp(frame.index[position]).date().isoformat()
    eval_date = pd.Timestamp(frame.index[position + 1]).date().isoformat()
    return {
        "rec_date": row_date,
        "eval_date": eval_date,
        "stock_code": str(code).zfill(6),
        "entry_close": round(close, 4),
        "next_open": round(next_open, 4),
        "next_open_return_pct": round(next_open_return, 4),
        "price_gap_anomaly": abs(next_open_return) > 30.0,
        "stock_diff": round(day_gain, 4),
        "prev_day_pct": round(previous_gain, 4),
        "return_5d_pct": round(return_5d, 4),
        "return_20d_pct": round(return_20d, 4),
        "trading_value": round(trading_value, 2),
        "volume_ratio20": round(volume_ratio20, 4),
        "ma5": round(ma5, 4),
        "ma20": round(ma20, 4),
        "ma60": round(ma60, 4),
        "above_ma5": close >= ma5,
        "above_ma20": close >= ma20,
        "ma5_above_ma20": ma5 >= ma20,
        "ma20_above_ma60": ma20 >= ma60,
        "near_high_pct": round(near_high, 4),
        "close_position_pct": round(close_position, 4),
        "rsi14": round(_rsi(history["Close"]), 4),
        "atr_pct": round(_atr_pct(history), 4),
    }


def _source_memberships(row: dict) -> list[str]:
    gain = _safe_float(row.get("stock_diff"))
    previous_gain = _safe_float(row.get("prev_day_pct"))
    trading_value = _safe_float(row.get("trading_value"))
    volume_ratio = _safe_float(row.get("volume_ratio20"))
    near_high = _safe_float(row.get("near_high_pct"))
    close_position = _safe_float(row.get("close_position_pct"))
    trend_up = bool(row.get("above_ma20")) and bool(row.get("ma5_above_ma20"))
    sources: list[str] = []
    if (
        2.0 <= gain <= 10.0
        and trading_value >= 50_000_000_000
        and volume_ratio >= 1.0
        and (near_high <= 3.0 or close_position >= 65.0)
    ):
        sources.append("leader")
    if (
        -3.5 <= gain <= 2.5
        and trend_up
        and trading_value >= 30_000_000_000
        and volume_ratio >= 0.5
        and 1.0 <= near_high <= 12.0
    ):
        sources.append("pullback")
    if (
        previous_gain >= 4.0
        and -4.0 <= gain <= 3.0
        and trend_up
        and trading_value >= 30_000_000_000
    ):
        sources.append("cooldown")
    if -3.0 <= gain <= 9.0 and trading_value >= 100_000_000_000 and volume_ratio >= 0.5:
        sources.append("large_value")
    if gain >= 2.0:
        sources.append("momentum")
    return sources


def _rank_source(rows: list[dict], source: str) -> list[dict]:
    if source == "leader":
        return sorted(rows, key=lambda row: (row["stock_diff"], row["trading_value"]), reverse=True)
    if source == "pullback":
        return sorted(rows, key=lambda row: (row["trading_value"], -abs(row["stock_diff"])), reverse=True)
    if source == "cooldown":
        return sorted(rows, key=lambda row: (row["prev_day_pct"], row["trading_value"]), reverse=True)
    if source == "large_value":
        return sorted(rows, key=lambda row: row["trading_value"], reverse=True)
    return sorted(rows, key=lambda row: row["stock_diff"], reverse=True)


def _candidate_pool_for_day(rows: list[dict], max_candidates: int) -> list[dict]:
    memberships = {row["stock_code"]: _source_memberships(row) for row in rows}
    quotas = {"leader": 15, "pullback": 12, "cooldown": 10, "large_value": 15, "momentum": 20}
    selected: dict[str, dict] = {}
    for source in SOURCE_PRIORITY:
        pool = [row for row in rows if source in memberships[row["stock_code"]]]
        for row in _rank_source(pool, source)[: quotas[source]]:
            code = row["stock_code"]
            if code not in selected and len(selected) >= max_candidates:
                continue
            if code not in selected:
                item = dict(row)
                item["candidate_source"] = source
                item["candidate_sources"] = []
                selected[code] = item
            if source not in selected[code]["candidate_sources"]:
                selected[code]["candidate_sources"].append(source)
    if not selected and rows:
        fallback = max(rows, key=lambda row: row["trading_value"])
        item = dict(fallback)
        item["candidate_source"] = "broad_fallback"
        item["candidate_sources"] = ["broad_fallback"]
        selected[item["stock_code"]] = item
    return list(selected.values())


def build_v3_candidate_rows(
    histories: dict[str, pd.DataFrame],
    since: date,
    until: date,
    *,
    max_candidates: int = 45,
    universe_codes_by_date: dict[str, set[str]] | None = None,
) -> tuple[list[dict], dict]:
    """Build a broad, daily capped candidate pool from preloaded histories.

    ``universe_codes_by_date``가 있으면 해당 날짜에 실제 포함됐던 종목만
    후보로 사용한다. 현재 종목 목록을 과거 전체에 적용하는 생존편향을
    피하기 위한 연구 경로이며, 전달하지 않으면 기존 동작을 유지한다.
    """
    normalised_universe = None
    allowed_dates_by_code: dict[str, set[str]] = defaultdict(set)
    if universe_codes_by_date is not None:
        normalised_universe = {
            str(day): {str(code).zfill(6) for code in codes}
            for day, codes in universe_codes_by_date.items()
        }
        for day, codes in normalised_universe.items():
            for code in codes:
                allowed_dates_by_code[code].add(day)

    rows_by_day: dict[str, list[dict]] = defaultdict(list)
    usable_codes = 0
    for code, raw_frame in histories.items():
        code6 = str(code).zfill(6)
        frame = _normalise_history(raw_frame)
        if len(frame) < 23:
            continue
        usable_codes += 1
        for position, timestamp in enumerate(frame.index[:-1]):
            row_date = pd.Timestamp(timestamp).date()
            if row_date < since or row_date > until:
                continue
            row_date_iso = row_date.isoformat()
            if normalised_universe is not None and row_date_iso not in allowed_dates_by_code.get(code6, set()):
                continue
            row = _feature_row(code6, frame, position)
            if row is not None:
                rows_by_day[row["rec_date"]].append(row)

    candidates: list[dict] = []
    per_day: list[dict] = []
    for day in sorted(rows_by_day):
        raw_rows = rows_by_day[day]
        if normalised_universe is not None:
            allowed = normalised_universe.get(day, set())
            raw_rows = [row for row in raw_rows if row["stock_code"] in allowed]
            if not raw_rows:
                continue
        selected = _candidate_pool_for_day(raw_rows, max_candidates)
        candidates.extend(selected)
        counts = Counter(source for row in selected for source in row.get("candidate_sources", []))
        per_day.append(
            {
                "rec_date": day,
                "scanned_count": len(raw_rows),
                "candidate_count": len(selected),
                "source_counts": dict(counts),
            }
        )
    metadata = {
        "since": since.isoformat(),
        "until": until.isoformat(),
        "input_codes": len(histories),
        "usable_codes": usable_codes,
        "candidate_days": len(per_day),
        "candidate_rows": len(candidates),
        "universe_mode": (
            "point_in_time_by_date"
            if universe_codes_by_date is not None
            else "fixed_current_universe"
        ),
        "per_day": per_day,
        "known_limitations": [
            "다음 거래일 일봉 시가를 공통 매도 기준으로 사용하며 NXT 08:00 첫 가격과 다를 수 있음",
            "당시 투자자 수급은 과거 시점으로 재현하지 않아 V3 핵심 가격·거래량 점수만 검증함",
        ],
    }
    if universe_codes_by_date is None:
        metadata["known_limitations"].insert(
            0,
            "현재 시점 종목 유니버스를 과거로 적용하므로 상장폐지 종목이 빠지는 생존편향이 있음",
        )
    return candidates, _enrich_dataset_metadata(candidates, metadata)


def _enrich_dataset_metadata(rows: list[dict], metadata: dict) -> dict:
    out = dict(metadata)
    total = len(rows)
    source_counts = Counter(str(row.get("candidate_source") or "unknown") for row in rows)
    under_2 = sum(_safe_float(row.get("stock_diff")) < 2.0 for row in rows)
    non_positive = sum(_safe_float(row.get("stock_diff")) <= 0.0 for row in rows)
    anomalies = [row for row in rows if bool(row.get("price_gap_anomaly"))]
    out["candidate_source_counts"] = dict(source_counts)
    out["under_2pct_count"] = under_2
    out["under_2pct_share_pct"] = round(under_2 / total * 100.0, 2) if total else 0.0
    out["non_positive_count"] = non_positive
    out["non_positive_share_pct"] = round(non_positive / total * 100.0, 2) if total else 0.0
    out["price_gap_anomaly_count"] = len(anomalies)
    out["price_gap_anomaly_codes"] = dict(Counter(str(row.get("stock_code")) for row in anomalies))
    return out


def _piecewise_score(value: float, points: tuple[tuple[float, float], ...]) -> float:
    ordered = sorted(points)
    if value <= ordered[0][0]:
        return ordered[0][1]
    if value >= ordered[-1][0]:
        return ordered[-1][1]
    for (left_x, left_y), (right_x, right_y) in zip(ordered, ordered[1:]):
        if left_x <= value <= right_x:
            ratio = (value - left_x) / (right_x - left_x)
            return left_y + (right_y - left_y) * ratio
    return 0.0


def v3_axis_scores(row: dict) -> dict[str, float]:
    gain_5d = _safe_float(row.get("return_5d_pct"))
    gain_20d = _safe_float(row.get("return_20d_pct"))
    trend = 0.0
    trend += 25.0 if row.get("above_ma20") else 0.0
    trend += 25.0 if row.get("ma5_above_ma20") else 0.0
    trend += 15.0 if row.get("ma20_above_ma60") else 0.0
    trend += _piecewise_score(gain_5d, ((-15, 0), (-3, 10), (0, 20), (8, 25), (15, 12), (30, 0)))
    trend += _piecewise_score(gain_20d, ((-30, 0), (-5, 3), (5, 8), (25, 10), (50, 3), (100, 0)))

    trading_value = _safe_float(row.get("trading_value"))
    value_score = _piecewise_score(
        trading_value,
        ((0, 0), (10_000_000_000, 20), (30_000_000_000, 55), (100_000_000_000, 85), (300_000_000_000, 100)),
    )
    volume_ratio = _safe_float(row.get("volume_ratio20"))
    volume_score = _piecewise_score(volume_ratio, ((0, 0), (0.5, 35), (1.0, 70), (2.5, 100), (5, 80), (15, 40), (50, 10)))
    liquidity = value_score * 0.65 + volume_score * 0.35

    day_gain = _safe_float(row.get("stock_diff"))
    day_position = _piecewise_score(
        day_gain,
        ((-10, 0), (-4, 30), (-1, 70), (1, 90), (4, 100), (6, 92), (7, 80), (10, 45), (15, 15), (25, 0)),
    )
    rsi = _safe_float(row.get("rsi14"), 50.0)
    rsi_score = _piecewise_score(rsi, ((0, 0), (30, 45), (45, 85), (60, 100), (70, 80), (80, 35), (90, 5), (100, 0)))
    near_high = _safe_float(row.get("near_high_pct"))
    location_score = _piecewise_score(near_high, ((-5, 40), (1, 65), (4, 100), (12, 85), (20, 50), (40, 15), (100, 0)))
    entry = day_position * 0.50 + rsi_score * 0.30 + location_score * 0.20

    atr = _safe_float(row.get("atr_pct"))
    atr_score = _piecewise_score(atr, ((0, 45), (2, 80), (4, 100), (6, 80), (8, 55), (12, 20), (20, 0)))
    close_position = _safe_float(row.get("close_position_pct"), 50.0)
    close_score = _piecewise_score(close_position, ((0, 10), (35, 45), (55, 85), (75, 100), (90, 75), (100, 45)))
    stability = atr_score * 0.65 + close_score * 0.35

    source_name = str(row.get("candidate_source") or "")
    source = {
        "pullback": 100.0,
        "cooldown": 90.0,
        "large_value": 80.0,
        "leader": 70.0,
        "momentum": 45.0,
        "broad_fallback": 55.0,
    }.get(source_name, 50.0)
    return {
        "trend": round(_bounded(trend), 4),
        "liquidity": round(_bounded(liquidity), 4),
        "entry": round(_bounded(entry), 4),
        "stability": round(_bounded(stability), 4),
        "source": round(_bounded(source), 4),
    }


def v3_hard_block_reasons(row: dict) -> list[str]:
    reasons: list[str] = []
    if _safe_float(row.get("entry_close")) <= 0:
        reasons.append("가격 데이터 없음")
    if _safe_float(row.get("trading_value")) < 10_000_000_000:
        reasons.append("거래대금 100억원 미만")
    if _safe_float(row.get("volume_ratio20")) < 0.20:
        reasons.append("거래량 고갈")
    if _safe_float(row.get("stock_diff")) >= 25.0:
        reasons.append("상한가급 추격")
    if _safe_float(row.get("rsi14")) >= 92.0:
        reasons.append("극단 과열")
    if _safe_float(row.get("atr_pct")) >= 18.0:
        reasons.append("변동성 과대")
    return reasons


def score_v3_row(row: dict, weights: dict[str, int]) -> dict:
    cached_axes = row.get("_v3_axis_scores")
    axes = dict(cached_axes) if isinstance(cached_axes, dict) else v3_axis_scores(row)
    cached_hard_blocks = row.get("_v3_hard_block_reasons")
    hard_block_reasons = (
        list(cached_hard_blocks)
        if isinstance(cached_hard_blocks, list)
        else v3_hard_block_reasons(row)
    )
    total_weight = sum(max(0, int(weights.get(axis, 0))) for axis in AXES)
    if total_weight <= 0:
        raise ValueError("V3 weights must have a positive sum")
    score = sum(axes[axis] * max(0, int(weights.get(axis, 0))) for axis in AXES) / total_weight
    gain = _safe_float(row.get("stock_diff"))
    chase_penalty = max(0.0, gain - 7.0) * 2.5
    score -= chase_penalty
    return {
        "score": round(_bounded(score), 4),
        "axes": axes,
        "chase_penalty": round(chase_penalty, 4),
        "hard_block_reasons": hard_block_reasons,
    }


def _emergency_risk_rank(item: dict) -> tuple[float, float, float]:
    """Prefer a mild hard-block over a toxic one when the user requires one pick."""
    penalty = 0.0
    for reason in item.get("v3_hard_block_reasons") or []:
        text = str(reason)
        if "가격 데이터 없음" in text:
            penalty += 1_000.0
        elif "상한가" in text or "추격" in text:
            penalty += 120.0
        elif "악재" in text or "횡령" in text or "배임" in text or "상장폐지" in text:
            penalty += 100.0
        elif "동시 매도" in text or "MA5" in text or "5일선" in text:
            penalty += 70.0
        elif "극단 과열" in text or "변동성 과대" in text:
            penalty += 55.0
        elif "거래대금" in text or "거래량" in text:
            penalty += 30.0
        else:
            penalty += 75.0
    return penalty, -_safe_float(item.get("v3_score")), -_safe_float(item.get("trading_value"))


def select_v3_for_day(
    rows: list[dict],
    *,
    weights: dict[str, int],
    regular_threshold: float,
    max_regular_picks: int = 3,
    minimum_daily_picks: int = 1,
    regular_gain_min_pct: float | None = None,
    regular_gain_max_pct: float | None = None,
) -> list[dict]:
    scored: list[dict] = []
    for row in rows:
        item = dict(row)
        score = score_v3_row(item, weights)
        item["v3_score"] = score["score"]
        item["v3_axes"] = score["axes"]
        item["v3_chase_penalty"] = score["chase_penalty"]
        item["v3_hard_block_reasons"] = score["hard_block_reasons"]
        scored.append(item)
    scored.sort(key=lambda item: (item["v3_score"], item.get("trading_value", 0)), reverse=True)
    regular = [
        item
        for item in scored
        if not item["v3_hard_block_reasons"] and item["v3_score"] >= regular_threshold
        and (
            regular_gain_min_pct is None
            or _safe_float(item.get("stock_diff")) >= regular_gain_min_pct
        )
        and (
            regular_gain_max_pct is None
            or _safe_float(item.get("stock_diff")) < regular_gain_max_pct
        )
    ]
    selected = regular[: max(1, max_regular_picks)]
    for item in selected:
        item["v3_tier"] = "regular"
        item["v3_selection_reason"] = "일반 기준 통과"

    if len(selected) < minimum_daily_picks:
        chosen = {item["stock_code"] for item in selected}
        safe_reserve = [
            item for item in scored if item["stock_code"] not in chosen and not item["v3_hard_block_reasons"]
        ]
        emergency = sorted(
            (item for item in scored if item["stock_code"] not in chosen),
            key=_emergency_risk_rank,
        )
        reserve_source = safe_reserve or emergency
        for item in reserve_source[: max(0, minimum_daily_picks - len(selected))]:
            item["v3_tier"] = "rescue" if not item["v3_hard_block_reasons"] else "emergency"
            item["v3_selection_reason"] = (
                "최소 1종목 보강 기준 최고점"
                if not item["v3_hard_block_reasons"]
                else "안전 후보 없음·데이터 확인 필요"
            )
            selected.append(item)
    return selected


def _return_stats(values: list[float]) -> dict:
    if not values:
        return {
            "count": 0,
            "avg_pct": 0.0,
            "median_pct": 0.0,
            "trimmed_mean_5pct": 0.0,
            "win_rate_pct": 0.0,
            "worst_5pct_avg": 0.0,
        }
    ordered = sorted(values)
    trim = int(len(ordered) * 0.05)
    trimmed = ordered[trim:-trim] if trim and len(ordered) > trim * 2 else ordered
    worst_n = max(1, math.ceil(len(ordered) * 0.05))
    return {
        "count": len(values),
        "avg_pct": round(sum(values) / len(values), 4),
        "median_pct": round(statistics.median(values), 4),
        "trimmed_mean_5pct": round(sum(trimmed) / len(trimmed), 4),
        "win_rate_pct": round(sum(value > 0 for value in values) / len(values) * 100.0, 2),
        "worst_5pct_avg": round(sum(ordered[:worst_n]) / worst_n, 4),
    }


def evaluate_v3_policy(
    rows: list[dict],
    dates: list[str],
    *,
    weights: dict[str, int],
    regular_threshold: float,
    config: V3WalkforwardConfig | None = None,
) -> dict:
    config = config or V3WalkforwardConfig()
    rows_by_day: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        rows_by_day[str(row["rec_date"])].append(row)
    selected: list[dict] = []
    empty_candidate_days = 0
    for day in dates:
        day_rows = rows_by_day.get(day, [])
        if not day_rows:
            empty_candidate_days += 1
            continue
        selected.extend(
            select_v3_for_day(
                day_rows,
                weights=weights,
                regular_threshold=regular_threshold,
                max_regular_picks=config.max_regular_picks,
                minimum_daily_picks=config.minimum_daily_picks,
                regular_gain_min_pct=config.regular_gain_min_pct,
                regular_gain_max_pct=config.regular_gain_max_pct,
            )
        )

    evaluated = [
        item
        for item in selected
        if not bool(item.get("price_gap_anomaly"))
        and abs(_safe_float(item.get("next_open_return_pct"))) <= config.anomaly_abs_return_pct
    ]
    per_day_returns: dict[str, list[float]] = defaultdict(list)
    row_returns: list[float] = []
    for item in evaluated:
        gross = _safe_float(item.get("next_open_return_pct"))
        net = (
            gross - float(config.friction_pct)
            if config.friction_pct is not None
            else estimated_domestic_net_return_pct(
                gross,
                market_tag=item.get("market_tag") or "[KRX]",
                trade_date=item.get("eval_date"),
            )
        )
        row_returns.append(net)
        per_day_returns[str(item["rec_date"])].append(net)
    daily_returns = [sum(per_day_returns[day]) / len(per_day_returns[day]) for day in sorted(per_day_returns)]
    equity = 1.0
    peak = 1.0
    max_drawdown = 0.0
    for value in daily_returns:
        equity *= max(0.0, 1.0 + value / 100.0)
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = min(max_drawdown, (equity / peak - 1.0) * 100.0)
    daily_stats = _return_stats(daily_returns)
    daily_stats["compound_return_pct"] = round((equity - 1.0) * 100.0, 4)
    daily_stats["max_drawdown_pct"] = round(max_drawdown, 4)
    chase_count = sum(_safe_float(item.get("stock_diff")) >= 7.0 for item in selected)
    rescue_count = sum(item.get("v3_tier") in ("rescue", "emergency") for item in selected)
    objective = (
        float(daily_stats["trimmed_mean_5pct"]) * 1.25
        + float(daily_stats["median_pct"]) * 1.25
        + float(daily_stats["avg_pct"]) * 0.25
        + (float(daily_stats["win_rate_pct"]) - 50.0) * 0.01
        + float(daily_stats["worst_5pct_avg"]) * 0.15
        + float(daily_stats["max_drawdown_pct"]) * 0.04
        - (chase_count / len(selected) * 100.0 if selected else 0.0) * 0.003
    )
    return {
        "weights": dict(weights),
        "regular_threshold": regular_threshold,
        "date_count": len(dates),
        "empty_candidate_days": empty_candidate_days,
        "selection_count": len(selected),
        "evaluated_count": len(evaluated),
        "anomaly_selected_count": len(selected) - len(evaluated),
        "avg_picks_per_day": round(len(selected) / len(dates), 4) if dates else 0.0,
        "minimum_pick_days_met": len(dates) - empty_candidate_days,
        "rescue_count": rescue_count,
        "rescue_share_pct": round(rescue_count / len(selected) * 100.0, 2) if selected else 0.0,
        "chase_7pct_plus_count": chase_count,
        "chase_7pct_plus_share_pct": round(chase_count / len(selected) * 100.0, 2) if selected else 0.0,
        "row_stats": _return_stats(row_returns),
        "daily_stats": daily_stats,
        "objective": round(objective, 6),
        "selected_rows": selected,
    }


def _weight_grid(step: int) -> list[dict[str, int]]:
    if step <= 0 or 100 % step:
        raise ValueError("weight_step must divide 100")
    values = range(0, 101, step)
    policies: list[dict[str, int]] = []
    for parts in itertools.product(values, repeat=len(AXES)):
        if sum(parts) != 100:
            continue
        weights = dict(zip(AXES, parts))
        if weights["entry"] < 20 or weights["trend"] > 60 or weights["source"] > 40:
            continue
        policies.append(weights)
    return policies


def _split_dates(dates: list[str], config: V3WalkforwardConfig) -> dict[str, list[str]]:
    count = len(dates)
    if count < 5:
        raise ValueError("at least five candidate dates are required")
    train_n = max(1, int(count * config.train_ratio))
    validation_n = max(1, int(count * config.validation_ratio))
    if train_n + validation_n >= count:
        validation_n = max(1, count - train_n - 1)
    return {
        "train": dates[:train_n],
        "validation": dates[train_n : train_n + validation_n],
        "test": dates[train_n + validation_n :],
    }


def optimise_v3_policy(rows: list[dict], config: V3WalkforwardConfig | None = None) -> dict:
    config = config or V3WalkforwardConfig()
    prepared_rows: list[dict] = []
    for row in rows:
        item = dict(row)
        item["_v3_axis_scores"] = v3_axis_scores(item)
        item["_v3_hard_block_reasons"] = v3_hard_block_reasons(item)
        prepared_rows.append(item)
    dates = sorted({str(row["rec_date"]) for row in prepared_rows})
    splits = _split_dates(dates, config)
    train_results: list[dict] = []
    for weights in _weight_grid(config.weight_step):
        for threshold in config.regular_thresholds:
            for max_regular_picks in config.regular_pick_options:
                policy_config = replace(config, max_regular_picks=max_regular_picks)
                result = evaluate_v3_policy(
                    prepared_rows,
                    splits["train"],
                    weights=weights,
                    regular_threshold=threshold,
                    config=policy_config,
                )
                result["max_regular_picks"] = max_regular_picks
                train_results.append(result)
    train_results.sort(
        key=lambda result: (
            result["objective"],
            result["regular_threshold"],
            -int(result["max_regular_picks"]),
        ),
        reverse=True,
    )
    shortlist = train_results[: max(1, config.validation_shortlist)]
    validation_results: list[dict] = []
    for train_result in shortlist:
        policy_config = replace(config, max_regular_picks=int(train_result["max_regular_picks"]))
        validation = evaluate_v3_policy(
            prepared_rows,
            splits["validation"],
            weights=train_result["weights"],
            regular_threshold=float(train_result["regular_threshold"]),
            config=policy_config,
        )
        validation["train_objective"] = train_result["objective"]
        validation["max_regular_picks"] = int(train_result["max_regular_picks"])
        validation_results.append(validation)
    validation_results.sort(
        key=lambda result: (
            result["objective"],
            result["train_objective"],
            result["regular_threshold"],
            -int(result["max_regular_picks"]),
        ),
        reverse=True,
    )
    chosen_validation = validation_results[0]
    chosen_weights = chosen_validation["weights"]
    chosen_threshold = float(chosen_validation["regular_threshold"])
    chosen_max_regular_picks = int(chosen_validation["max_regular_picks"])
    chosen_config = replace(config, max_regular_picks=chosen_max_regular_picks)
    train_final = evaluate_v3_policy(
        prepared_rows,
        splits["train"],
        weights=chosen_weights,
        regular_threshold=chosen_threshold,
        config=chosen_config,
    )
    test_final = evaluate_v3_policy(
        prepared_rows,
        splits["test"],
        weights=chosen_weights,
        regular_threshold=chosen_threshold,
        config=chosen_config,
    )
    return {
        "format_version": "sori_v3_daily_bar_walkforward_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "config": asdict(config),
        "axis_definitions": {
            "trend": "5·20·60일선과 5·20일 누적 흐름",
            "liquidity": "거래대금과 20일 대비 거래량",
            "entry": "당일 상승률·RSI·20일 고점과의 거리",
            "stability": "ATR 변동성과 당일 종가 위치",
            "source": "눌림목·식힘·거래대금·주도·모멘텀 후보 유형",
        },
        "split_ranges": {
            name: [split[0], split[-1]] if split else [] for name, split in splits.items()
        },
        "split_day_counts": {name: len(split) for name, split in splits.items()},
        "search": {
            "weight_count": len(_weight_grid(config.weight_step)),
            "threshold_count": len(config.regular_thresholds),
            "pick_option_count": len(config.regular_pick_options),
            "train_policy_count": len(train_results),
            "validation_shortlist": len(shortlist),
            "test_used_for_policy_selection": False,
        },
        "chosen_policy": {
            "weights": chosen_weights,
            "regular_threshold": chosen_threshold,
            "minimum_daily_picks": config.minimum_daily_picks,
            "max_regular_picks": chosen_max_regular_picks,
        },
        "train": train_final,
        "validation": chosen_validation,
        "test": test_final,
        "production_readiness": {
            "ready": False,
            "reasons": [
                "현재 상장 종목 기준 생존편향이 남아 있음",
                "일봉 시가는 NXT 08:00 첫 매도 가격을 재현하지 못함",
                "과거 투자자 수급을 포함하지 않은 핵심 가격·거래량 시험임",
                "연구 방법을 다듬는 동안 마지막 구간 결과를 이미 관찰했으므로 봉인된 최종시험으로 볼 수 없음",
                "최종 구간 최대 낙폭이 운영 목표 후보인 -10%보다 큼",
            ],
        },
        "top_train_policies": [
            {
                "weights": result["weights"],
                "regular_threshold": result["regular_threshold"],
                "max_regular_picks": result["max_regular_picks"],
                "objective": result["objective"],
            }
            for result in shortlist
        ],
    }


def load_bulk_histories(
    codes: list[str] | tuple[str, ...],
    *,
    days: int = 900,
    progress_callback: Callable[[str], None] | None = None,
) -> dict[str, pd.DataFrame]:
    from stock.data import get_ohlcv

    histories: dict[str, pd.DataFrame] = {}
    for index, code in enumerate(codes, 1):
        frame = get_ohlcv(str(code).zfill(6), days=days)
        if frame is not None and not frame.empty:
            histories[str(code).zfill(6)] = frame
        if progress_callback and (index == 1 or index % 10 == 0 or index == len(codes)):
            progress_callback(f"OHLCV {index}/{len(codes)} · usable {len(histories)}")
    return histories


def write_v3_candidate_dataset(
    rows: list[dict],
    metadata: dict,
    path: str | Path,
) -> Path:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format_version": "sori_v3_daily_bar_candidates_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "metadata": metadata,
        "candidate_rows": rows,
    }
    output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return output


def load_v3_candidate_dataset(path: str | Path) -> tuple[list[dict], dict]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("format_version") != "sori_v3_daily_bar_candidates_v1":
        raise ValueError("unsupported V3 candidate dataset format")
    rows = payload.get("candidate_rows")
    metadata = payload.get("metadata")
    if not isinstance(rows, list) or not isinstance(metadata, dict):
        raise ValueError("invalid V3 candidate dataset")
    return rows, _enrich_dataset_metadata(rows, metadata)


def render_v3_walkforward_markdown(payload: dict, dataset_summary: dict) -> str:
    policy = payload["chosen_policy"]
    lines = [
        "# SORI V3 일봉 워크포워드 연구",
        "",
        f"- 후보 기간: {dataset_summary.get('since')} ~ {dataset_summary.get('until')}",
        f"- 후보: {dataset_summary.get('candidate_rows', 0):,}건 / {dataset_summary.get('candidate_days', 0):,}일",
        f"- 사용 종목: {dataset_summary.get('usable_codes', 0):,} / {dataset_summary.get('input_codes', 0):,}",
        f"- +2% 미만 후보: {dataset_summary.get('under_2pct_share_pct', 0):.2f}% · 보합/하락 후보: {dataset_summary.get('non_positive_share_pct', 0):.2f}%",
        f"- 첫 가격 단절 의심: {dataset_summary.get('price_gap_anomaly_count', 0):,}건",
        (
            f"- 추가 비교 비용: {float(payload['config']['friction_pct']):.2f}%"
            if payload["config"].get("friction_pct") is not None
            else "- 비용: 토스 국내주식 수수료와 매도세금 차감"
        ),
        "- 최종시험 구간은 점수 선택에 사용하지 않음",
        "",
        "## 선택된 V3 연구 정책",
        "",
        f"- 일반 추천 컷: {policy['regular_threshold']:.1f}점",
        f"- 하루 일반 추천 최대 {policy['max_regular_picks']}종목, 최소 {policy['minimum_daily_picks']}종목",
        f"- 축 가중치: {policy['weights']}",
        "",
        "## 최소 1종목 계약과 현재 적용 상태",
        "",
        "- 정상 기준을 통과하면 점수순으로 최대 2종목을 고른다.",
        "- 정상 후보가 없으면 독성 차단 사유가 없는 최고점 1종목을 `보충`으로 고른다.",
        "- 모든 후보가 차단된 날에도 상대적으로 약한 위험부터 `비상` 1종목을 고르고 매수 전 확인 문구를 붙인다.",
        "- 후보 데이터 자체가 없으면 종목을 지어내지 않고 데이터 수집 실패로 기록한다.",
        "- 현재는 `v3_shadow` 명시 모드만 구현했으며 15:00 운영 발송은 아직 mixed_v2 그대로다.",
        "",
        "| 구간 | 날짜 | 추천 | 보강 비중 | +7% 이상 추격 비중 | 일평균 | 일중앙값 | 수익일 | 누적 복리 | 최대 낙폭 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, label in (("train", "학습"), ("validation", "검증"), ("test", "최종시험")):
        result = payload[name]
        daily = result["daily_stats"]
        date_range = payload["split_ranges"][name]
        dates = " ~ ".join(date_range)
        lines.append(
            f"| {label} | {dates} | {result['selection_count']:,} | {result['rescue_share_pct']:.2f}% | "
            f"{result['chase_7pct_plus_share_pct']:.2f}% | {daily['avg_pct']:+.3f}% | "
            f"{daily['median_pct']:+.3f}% | {daily['win_rate_pct']:.2f}% | "
            f"{daily['compound_return_pct']:+.2f}% | {daily['max_drawdown_pct']:+.2f}% |"
        )
    lines.extend(
        [
            "",
            "## 운영 전환 판정",
            "",
            f"- 판정: {'가능' if payload['production_readiness']['ready'] else '아직 불가'}",
        ]
    )
    lines.extend(f"- {reason}" for reason in payload["production_readiness"]["reasons"])
    lines.extend(
        [
            "",
            "## 해석 제한",
            "",
        ]
    )
    lines.extend(f"- {item}" for item in dataset_summary.get("known_limitations", []))
    lines.extend(
        [
            "- 이 결과가 양호해도 과거 수급·NXT 첫 가격을 합친 최종 시뮬레이션 전에는 운영 V3로 전환하지 않는다.",
            "- 최소 1종목 보강 성과와 일반 추천 성과를 다음 단계에서 따로 비교한다.",
            "",
        ]
    )
    return "\n".join(lines)


def write_v3_walkforward_reports(
    payload: dict,
    dataset_summary: dict,
    *,
    json_path: str | Path,
    markdown_path: str | Path,
) -> tuple[Path, Path]:
    json_output = Path(json_path)
    markdown_output = Path(markdown_path)
    json_output.parent.mkdir(parents=True, exist_ok=True)
    markdown_output.parent.mkdir(parents=True, exist_ok=True)
    compact_payload = dict(payload)
    for split in ("train", "validation", "test"):
        compact_payload[split] = dict(compact_payload[split])
        compact_payload[split].pop("selected_rows", None)
    output = {"dataset_summary": dataset_summary, "walkforward": compact_payload}
    json_output.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    markdown_output.write_text(
        render_v3_walkforward_markdown(payload, dataset_summary),
        encoding="utf-8",
        newline="\n",
    )
    return json_output, markdown_output
