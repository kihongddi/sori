"""운영·연구가 함께 사용하는 V3 계산식. 자료 수집·시뮬레이션 실행 없음."""
from __future__ import annotations
import math
from typing import Any
from stock.theme_diversify import select_with_theme_diversify
AXES = ("trend", "liquidity", "entry", "stability", "source")
V3_DEFAULT_WEIGHTS = {"trend": 20, "liquidity": 0, "entry": 80, "stability": 0, "source": 0}
V3_MAX_DAILY_GAIN = 15.0
V3_MA5_WARNING_PREFIXES = ("종가 < MA5", "5일선 이탈", "MA5 이탈")

def _bounded(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, float(value)))


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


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
    trend += 15.0 if row.get("ma20_above_ma50") else 0.0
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
    if _safe_float(row.get("stock_diff")) >= V3_MAX_DAILY_GAIN:
        reasons.append(f"추격매수 제한 (당일 +{V3_MAX_DAILY_GAIN:g}% 이상)")
    if _safe_float(row.get("rsi14")) >= 92.0:
        reasons.append("극단 과열")
    if _safe_float(row.get("atr_pct")) >= 18.0:
        reasons.append("변동성 과대")
    return reasons


def score_v3_row(row: dict, weights: dict[str, int]) -> dict:
    cached_axes = row.get("_v3_axis_scores")
    axes = dict(cached_axes) if isinstance(cached_axes, dict) else v3_axis_scores(row)
    cached_hard_blocks = row.get("_v3_hard_block_reasons")
    hard_block_reasons = v3_hard_block_reasons(row)
    if isinstance(cached_hard_blocks, list):
        legacy_blocks = [reason for reason in cached_hard_blocks
                         if not str(reason).startswith(V3_MA5_WARNING_PREFIXES)]
        hard_block_reasons = list(dict.fromkeys(hard_block_reasons + legacy_blocks))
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
    max_regular_picks: int = 2,
    minimum_daily_picks: int = 1,
    regular_gain_min_pct: float | None = None,
    regular_gain_max_pct: float | None = None,
) -> list[dict]:
    scored: list[dict] = []
    for row in rows:
        if _safe_float(row.get("stock_diff")) >= V3_MAX_DAILY_GAIN:
            continue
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
    selected = select_with_theme_diversify(regular, max(1, max_regular_picks), score_key=None)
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
        for item in select_with_theme_diversify(
            reserve_source, minimum_daily_picks - len(selected), previous=selected, score_key=None
        ):
            item["v3_tier"] = "rescue" if not item["v3_hard_block_reasons"] else "emergency"
            item["v3_selection_reason"] = (
                "최소 1종목 보강 기준 최고점"
                if not item["v3_hard_block_reasons"]
                else "안전 후보 없음·데이터 확인 필요"
            )
            selected.append(item)
    return selected
