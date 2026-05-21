"""SORI entry and trade discipline helpers.

This module adds a lightweight judgment layer on top of the existing
overnight strategy. It intentionally does not change ranking, score, or
exclusion logic; it only produces short guidance that can be stored and shown
inside existing SORI reports.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _last_row(df: pd.DataFrame | None) -> dict[str, Any]:
    if df is None or df.empty:
        return {}
    return df.iloc[-1].to_dict()


def _col(df: pd.DataFrame | None, name: str) -> pd.Series:
    if df is None or df.empty or name not in df.columns:
        return pd.Series(dtype="float64")
    return pd.to_numeric(df[name], errors="coerce").dropna()


def _pct(new: float, old: float) -> float:
    if not old:
        return 0.0
    return (new / old - 1.0) * 100.0


def _clean_notes(notes: list[str], limit: int = 4) -> list[str]:
    cleaned: list[str] = []
    for note in notes:
        text = str(note).strip()
        if text and text not in cleaned:
            cleaned.append(text)
        if len(cleaned) >= limit:
            break
    return cleaned


@dataclass(frozen=True)
class EntryShape:
    price: float = 0.0
    day_change_pct: float = 0.0
    volume_ratio: float = 0.0
    prev_high: float = 0.0
    prev_low: float = 0.0
    breakout_pct: float = 0.0
    upper_wick_pct: float = 0.0
    lower_wick_pct: float = 0.0
    close_position_pct: float = 50.0


def _build_entry_shape(
    df: pd.DataFrame | None,
    stock: dict[str, Any] | None = None,
    current_price: float | None = None,
) -> EntryShape:
    stock = stock or {}
    row = _last_row(df)

    close = _to_float(row.get("Close") or row.get("close"))
    open_price = _to_float(row.get("Open") or row.get("open"), close)
    high = _to_float(row.get("High") or row.get("high"), close)
    low = _to_float(row.get("Low") or row.get("low"), close)
    price = _to_float(current_price, close) or close

    close_series = _col(df, "Close")
    high_series = _col(df, "High")
    low_series = _col(df, "Low")
    volume_series = _col(df, "Volume")

    prev_close = _to_float(close_series.iloc[-2], close) if len(close_series) >= 2 else close
    prev_high = _to_float(high_series.iloc[-21:-1].max()) if len(high_series) >= 2 else high
    prev_low = _to_float(low_series.iloc[-21:-1].min()) if len(low_series) >= 2 else low

    stock_change = stock.get("stock_diff")
    day_change_pct = _to_float(stock_change, _pct(price, prev_close))

    volume_ratio = _to_float(stock.get("volume_ratio20"))
    if not volume_ratio and len(volume_series) >= 21:
        avg_volume = _to_float(volume_series.iloc[-21:-1].mean())
        if avg_volume:
            volume_ratio = _to_float(volume_series.iloc[-1]) / avg_volume

    range_price = max(high - low, 0.0)
    body_high = max(open_price, close)
    body_low = min(open_price, close)
    upper_wick_pct = (max(high - body_high, 0.0) / close * 100.0) if close else 0.0
    lower_wick_pct = (max(body_low - low, 0.0) / close * 100.0) if close else 0.0
    close_position_pct = ((close - low) / range_price * 100.0) if range_price else 50.0
    breakout_pct = _pct(price, prev_high) if prev_high else 0.0

    return EntryShape(
        price=price,
        day_change_pct=day_change_pct,
        volume_ratio=volume_ratio,
        prev_high=prev_high,
        prev_low=prev_low,
        breakout_pct=breakout_pct,
        upper_wick_pct=upper_wick_pct,
        lower_wick_pct=lower_wick_pct,
        close_position_pct=close_position_pct,
    )


def analyze_entry_discipline(
    df: pd.DataFrame | None = None,
    stock: dict[str, Any] | None = None,
    *,
    current_price: float | None = None,
    news_texts: list[str] | None = None,
) -> dict[str, Any]:
    """Return short guidance for the existing overnight entry decision.

    The return value is intentionally descriptive only. Callers must not use it
    to change screen scores, buckets, or sort order in this phase.
    """

    stock = stock or {}
    shape = _build_entry_shape(df, stock=stock, current_price=current_price)
    notes: list[str] = []
    positives: list[str] = []
    cautions: list[str] = []

    has_price_data = bool(shape.price)
    is_limit_like = bool(stock.get("is_sanghan")) or shape.day_change_pct >= 28.0
    is_hot_move = shape.day_change_pct >= 15.0
    is_breakout = bool(shape.prev_high and shape.breakout_pct >= 0.5)
    volume_active = shape.volume_ratio >= 1.5
    upper_pressure = shape.upper_wick_pct >= 3.5 and shape.close_position_pct < 65.0
    lower_support = shape.lower_wick_pct >= 2.5 and shape.close_position_pct >= 45.0

    if not has_price_data:
        summary = "한 줄 판단: 가격 흐름이 부족해 오늘은 결론보다 관찰이 먼저입니다."
        return {
            "summary": summary,
            "notes": ["가격 데이터가 부족해 추격 여부를 단정하지 않습니다."],
            "positives": [],
            "cautions": ["데이터 보강 후 다시 확인이 필요합니다."],
            "levels": {},
            "flags": {
                "observe_only": True,
                "needs_breakout": False,
                "chasing_risk": False,
                "profit_discipline": False,
            },
        }

    if is_breakout and volume_active and not upper_pressure:
        positives.append("전고점 위에서 거래량이 붙어 단기 힘은 살아 있습니다.")
        notes.append("지금 바로 따라붙기보다는 종가가 전고점 위를 지키는지 확인하면 좋습니다.")
    elif volume_active and shape.prev_high and shape.price < shape.prev_high:
        notes.append("거래량은 들어왔지만 아직 전고점 돌파 확인이 필요한 자리입니다.")
        cautions.append("바닥권 거래량 증가는 매수 확정이 아니라 관심에 올려둘 근거로 봅니다.")
    elif lower_support and volume_active:
        positives.append("아래에서 받은 흔적과 거래량 증가가 같이 보여 관심권에 둘 수 있습니다.")
        notes.append("다만 전고점 돌파 전까지는 관찰만 할 자리로 보는 편이 안전합니다.")

    if is_limit_like:
        cautions.append("상한가에 가까운 급등 구간은 빨리 들어가 빨리 나오겠다는 생각이 흔들릴 수 있습니다.")
        notes.append("추천은 가능해도 수익 구간이 오면 짧게 정리하는 쪽이 맞습니다.")
    elif is_hot_move:
        cautions.append("오늘 이미 많이 오른 자리라 추격 매수 느낌이 강해질 수 있습니다.")
        notes.append("내일 아침 +3~5% 구간이 오면 미련 없이 줄이는 계획이 필요합니다.")

    if upper_pressure:
        cautions.append("장중 위에서 눌린 흔적이 있어 고점 욕심은 줄이는 편이 좋습니다.")
        notes.append("윗꼬리가 길면 다음날 초반 수익을 길게 보지 않는 쪽이 낫습니다.")

    if not positives and not cautions:
        notes.append("지금 바로 강하게 따라붙기보다 종가 위치와 거래량을 함께 확인할 자리입니다.")

    if news_texts:
        notes.append("뉴스 재료는 가격 흐름과 같이 확인할 때 의미가 커집니다.")

    if is_limit_like or is_hot_move:
        decision = "오늘 들어갈 수는 있지만 이미 달린 느낌이 있어 내일 아침 수익 구간은 짧게 정리하는 쪽"
    elif upper_pressure:
        decision = "관심은 둘 수 있지만 윗꼬리가 있어 전고점 돌파와 종가 유지 확인을 먼저 보는 쪽"
    elif is_breakout and volume_active:
        decision = "전고점 돌파와 거래량이 같이 보여 종가 유지 여부를 보고 접근할 수 있는 쪽"
    elif volume_active or lower_support:
        decision = "관심에 올려두되 전고점 돌파 확인 전에는 서두르지 않는 쪽"
    else:
        decision = "무리해서 따라붙기보다 종가와 다음 저항 돌파를 확인하는 쪽"

    summary = f"한 줄 판단: {decision}입니다."
    return {
        "summary": summary,
        "notes": _clean_notes(notes),
        "positives": _clean_notes(positives),
        "cautions": _clean_notes(cautions),
        "levels": {
            "price": round(shape.price, 2),
            "prev_high": round(shape.prev_high, 2),
            "prev_low": round(shape.prev_low, 2),
            "day_change_pct": round(shape.day_change_pct, 2),
            "volume_ratio": round(shape.volume_ratio, 2),
            "breakout_pct": round(shape.breakout_pct, 2),
            "upper_wick_pct": round(shape.upper_wick_pct, 2),
            "lower_wick_pct": round(shape.lower_wick_pct, 2),
            "close_position_pct": round(shape.close_position_pct, 2),
        },
        "flags": {
            "observe_only": not is_breakout and (volume_active or lower_support),
            "needs_breakout": bool(shape.prev_high and shape.price < shape.prev_high),
            "chasing_risk": bool(is_limit_like or is_hot_move or upper_pressure),
            "profit_discipline": bool(is_limit_like or is_hot_move or upper_pressure),
        },
    }


def format_entry_guidance(analysis: dict[str, Any] | None, *, max_notes: int = 2) -> str:
    """Format guidance without adding a separate feature title."""

    if not analysis:
        return ""
    summary = str(analysis.get("summary") or "").strip()
    notes = _clean_notes(list(analysis.get("notes") or []), limit=max_notes)
    if not summary and not notes:
        return ""
    lines = [summary] if summary else []
    for note in notes:
        lines.append(f"- 확인할 점: {note}")
    return "\n".join(lines)


def review_trade_discipline(
    execution: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Review whether a real trade followed the planned short-exit discipline."""

    execution = execution or {}
    context = context or {}
    side = str(execution.get("side") or execution.get("trade_type") or "").lower()
    return_pct = _to_float(context.get("return_pct") or execution.get("return_pct"))
    high_miss_pct = _to_float(context.get("high_miss_pct") or context.get("miss_from_high_pct"))
    sold_from_low_pct = _to_float(context.get("sold_from_low_pct"))
    day_change_pct = _to_float(context.get("day_change_pct") or execution.get("day_change_pct"))
    upper_wick_pct = _to_float(context.get("upper_wick_pct"))

    notes: list[str] = []
    followed_plan: bool | None = None

    if "buy" in side or "매수" in side:
        if day_change_pct >= 15.0 or upper_wick_pct >= 3.5:
            notes.append("급등 뒤에 따라붙은 매수에 가까워 다음날 수익 구간을 짧게 봐야 합니다.")
            followed_plan = False
        else:
            notes.append("매수 자체는 무리한 추격보다 계획 확인에 가까운 형태입니다.")
            followed_plan = True
    else:
        if 3.0 <= return_pct <= 7.0 and high_miss_pct <= 3.0:
            notes.append("계획 수익 구간에서 비교적 깔끔하게 정리했습니다.")
            followed_plan = True
        elif return_pct >= 3.0 and high_miss_pct > 5.0:
            notes.append("수익은 냈지만 고점 욕심 뒤 반납이 커진 매도입니다.")
            followed_plan = False
        elif return_pct < 0.0 and sold_from_low_pct <= 2.0:
            notes.append("손실 구간에서 저점 가까이 밀린 뒤 정리되어 아쉬운 매도입니다.")
            followed_plan = False
        elif return_pct >= 0.0:
            notes.append("수익은 지켰지만 고점과 저점 사이 매도 위치를 같이 확인해야 합니다.")
            followed_plan = True
        else:
            notes.append("계획한 방어선보다 손실 관리가 늦었는지 확인이 필요합니다.")
            followed_plan = False

    summary = " ".join(notes[:2])
    return {
        "summary": summary,
        "notes": _clean_notes(notes),
        "followed_plan": followed_plan,
        "metrics": {
            "return_pct": round(return_pct, 2),
            "high_miss_pct": round(high_miss_pct, 2),
            "sold_from_low_pct": round(sold_from_low_pct, 2),
        },
    }
