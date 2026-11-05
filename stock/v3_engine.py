"""V3 연구 점수를 운영 후보 형식에 적용하는 그림자 선택기.

이 모듈은 발송 스케줄을 바꾸지 않는다. ``screen_stocks``의 명시적인
``v3_shadow`` 모드에서만 사용하며, 운영 전환 전 점수와 최소 1픽 동작을
기록하고 비교하기 위한 단계다.
"""

from __future__ import annotations

import math
from typing import Any
from stock.kiwoom_api import has_trade_execution_strength

from stock.v3_scoring import (
    V3_MAX_DAILY_GAIN, V3_MA5_WARNING_PREFIXES as _MA5_WARNING_PREFIXES,
    score_v3_row, select_v3_for_day, v3_hard_block_reasons,
)


V3_ENGINE_NAME = "v3_shadow"
V3_ENGINE_VERSION = "v3_shadow_scoring_inputs_20261105"
V3_UPPER_WICK_WARNING_PCT = 4.0
V3_WEIGHTS = {
    "trend": 0,
    "liquidity": 60,
    "entry": 40,
    "stability": 0,
    "source": 0,
}
V3_REGULAR_THRESHOLD = 75.0
V3_STRICT_SHADOW_THRESHOLD = 80.0
V3_MAX_REGULAR_PICKS = 2
V3_MINIMUM_DAILY_PICKS = 1
V3_GAIN_BAND_MIN_PCT = 2.0
V3_GAIN_BAND_MAX_PCT = 6.0


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _nested(mapping: dict, *path: str, default: Any = None) -> Any:
    current: Any = mapping
    for key in path:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
    return default if current is None else current


def _source_for_research(candidate: dict) -> str:
    """Map live collector labels to the historical research source vocabulary."""
    raw_sources = candidate.get("candidate_sources") or [candidate.get("candidate_source")]
    if isinstance(raw_sources, str):
        raw_sources = [raw_sources]
    sources = [
        str(value or "").strip().lower()
        for value in raw_sources
        if str(value or "").strip()
    ]
    aliases = (
        (("pullback", "눌림"), "pullback"),
        (("cooldown", "식힘"), "cooldown"),
        (("value_rank", "large_value", "거래대금"), "large_value"),
        (("leader", "market_leader", "theme", "상승테마"), "leader"),
        (("momentum", "volume_surge", "volume_record", "condition"), "momentum"),
    )
    for needles, label in aliases:
        if any(any(needle in source for needle in needles) for source in sources):
            return label
    return "broad_fallback"


def live_candidate_to_v3_row(candidate: dict) -> dict:
    """Translate one enriched screener candidate into leakage-free V3 inputs."""
    item = dict(candidate)
    technical = item.get("overnight_technical") or {}
    price = _number(item.get("current_price") or item.get("close_price"))
    ma20 = _number(item.get("ma20"))
    ma50 = _number(item.get("ma50"))
    ma5 = _number(item.get("ma5"))
    resistance = _number(_nested(technical, "levels", "resistance_20d_high"))
    near_high_pct = (resistance - price) / resistance * 100.0 if resistance > 0 and price > 0 else 0.0

    close_position = item.get("close_position_pct")
    if close_position is None:
        close_position = _nested(item, "discipline_json", "levels", "close_position_pct")
    atr_pct = _number(_nested(technical, "raw", "atr_pct"))
    if atr_pct <= 0:
        atr_pct = _number(_nested(technical, "axes", "volatility", "atr", "atr_pct"))

    code = str(item.get("stock_code") or item.get("code") or "").strip().split("_")[0]
    row = {
        **item,
        "stock_code": code.zfill(6) if code else "",
        "entry_close": price,
        "return_5d_pct": _number(item["return_5d_pct"]) if item.get("return_5d_pct") is not None else None,
        "return_20d_pct": _number(item["return_20d_pct"]) if item.get("return_20d_pct") is not None else None,
        "trading_value": _number(item.get("trading_value")),
        "volume_ratio20": _number(item.get("volume_ratio20")),
        "above_ma20": bool(price > 0 and ma20 > 0 and price >= ma20),
        "ma5_above_ma20": item.get("ma5_above_ma20", bool(ma5 > 0 and ma20 > 0 and ma5 >= ma20)),
        "ma20_above_ma50": bool(ma20 > 0 and ma50 > 0 and ma20 >= ma50),
        "near_high_pct": near_high_pct,
        "close_position_pct": _number(close_position) if close_position is not None else None,
        "rsi14": _number(item.get("rsi"), 50.0),
        "atr_pct": atr_pct,
        "candidate_source": _source_for_research(item),
    }

    raw_notes = item.get("risk_warnings") or []
    if isinstance(raw_notes, str):
        raw_notes = [raw_notes]
    notes = [str(note) for note in raw_notes
             if str(note).strip() and not str(note).startswith(_MA5_WARNING_PREFIXES)]
    upper_wick = _number(_nested(item, "discipline_json", "levels", "upper_wick_pct",
                                default=item.get("upper_wick_pct")))
    if upper_wick >= V3_UPPER_WICK_WARNING_PCT:
        notes.append(f"윗꼬리 {upper_wick:.2f}%로 장중 고점에서 밀림")
    above_ma5 = item.get("above_ma5")
    if above_ma5 is False or (above_ma5 is None and ma5 > 0 and 0 < price <= ma5):
        notes.append("5일선 이하에서 거래 중")
    row["risk_warnings"] = list(dict.fromkeys(notes))

    hard_reasons = v3_hard_block_reasons(row)
    # V2의 실제 탈락 사유만 이어받고, 승인된 5일선 조건은 주의 표시로 남긴다.
    if str(item.get("legacy_bucket") or item.get("bucket") or "") == "ultra_high_risk":
        legacy_blocks = item.get("legacy_block_reasons", raw_notes)
        if isinstance(legacy_blocks, str):
            legacy_blocks = [legacy_blocks]
        hard_reasons.extend(str(reason) for reason in (legacy_blocks or [])
                            if str(reason).strip() and not str(reason).startswith(_MA5_WARNING_PREFIXES))
    if bool(item.get("is_sanghan")):
        hard_reasons.append("상한가 종목")
    row["_v3_hard_block_reasons"] = list(dict.fromkeys(hard_reasons))
    return row


def select_live_v3_candidates(
    candidates: list[dict],
    *,
    weights: dict[str, int] | None = None,
    regular_threshold: float = V3_REGULAR_THRESHOLD,
    max_regular_picks: int = V3_MAX_REGULAR_PICKS,
    minimum_daily_picks: int = V3_MINIMUM_DAILY_PICKS,
    regular_gain_range: tuple[float, float] | None = None,
) -> dict:
    """Score live candidates and return regular/rescue/emergency selections.

    필수 자료와 15% 급등 제외 기준을 통과한 후보 안에서 최소 추천을 적용한다.
    필수 자료가 없으면 추천을 만들어내지 않는다.
    """
    rows_by_code: dict[str, dict] = {}
    unavailable_codes = []
    for candidate in candidates or []:
        if not has_trade_execution_strength(candidate):
            unavailable_codes.append(str(candidate.get("stock_code") or candidate.get("code") or ""))
            continue
        row = live_candidate_to_v3_row(candidate)
        code = str(row.get("stock_code") or "")
        if not code:
            continue
        previous = rows_by_code.get(code)
        if previous is None or _number(row.get("trading_value")) > _number(previous.get("trading_value")):
            rows_by_code[code] = row

    rows = list(rows_by_code.values())
    scored_candidates: list[dict] = []
    for row in rows:
        item = dict(row)
        result = score_v3_row(item, weights or V3_WEIGHTS)
        item["v3_score"] = result["score"]
        item["v3_axes"] = result["axes"]
        item["v3_chase_penalty"] = result["chase_penalty"]
        item["v3_hard_block_reasons"] = result["hard_block_reasons"]
        scored_candidates.append(item)
    scored_candidates.sort(
        key=lambda item: (item.get("v3_score", 0), item.get("trading_value", 0)),
        reverse=True,
    )
    selected = select_v3_for_day(
        rows,
        weights=weights or V3_WEIGHTS,
        regular_threshold=regular_threshold,
        max_regular_picks=max_regular_picks,
        minimum_daily_picks=minimum_daily_picks,
        regular_gain_min_pct=regular_gain_range[0] if regular_gain_range else None,
        regular_gain_max_pct=regular_gain_range[1] if regular_gain_range else None,
    ) if rows else []

    for item in selected:
        tier = str(item.get("v3_tier") or "")
        item["selection_engine"] = V3_ENGINE_NAME
        item["selection_engine_version"] = V3_ENGINE_VERSION
        item["bucket"] = "main" if tier == "regular" else "risk"
        item["two_way_bucket"] = item["bucket"]
        item["main_selection_reason"] = f"v3_{tier}"
        notes = list(item["risk_warnings"])
        if tier == "rescue":
            notes.append("V3 최소 1종목 보충: 정상 기준 미달")
        elif tier == "emergency":
            notes.append("V3 비상 1종목: 안전 후보 없음·매수 전 위험 확인 필수")
        item["risk_warnings"] = list(dict.fromkeys(notes))

    regular = [item for item in selected if item.get("v3_tier") == "regular"]
    reserve = [item for item in selected if item.get("v3_tier") in {"rescue", "emergency"}]
    return {
        "main": regular,
        "risk": reserve,
        "selected": selected,
        "scored_candidates": scored_candidates,
        "candidate_count": len(rows),
        "minimum_pick_satisfied": len(selected) >= minimum_daily_picks,
        "data_unavailable": not rows,
        "execution_strength_unavailable_codes": unavailable_codes,
        "policy": {
            "engine": V3_ENGINE_NAME,
            "version": V3_ENGINE_VERSION,
            "weights": dict(weights or V3_WEIGHTS),
            "regular_threshold": float(regular_threshold),
            "max_regular_picks": int(max_regular_picks),
            "minimum_daily_picks": int(minimum_daily_picks),
            "max_daily_gain_pct": V3_MAX_DAILY_GAIN,
            "upper_wick_warning_pct": V3_UPPER_WICK_WARNING_PCT,
            "regular_gain_range": list(regular_gain_range) if regular_gain_range else None,
        },
    }
