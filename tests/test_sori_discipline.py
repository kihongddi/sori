from __future__ import annotations

import pandas as pd

from stock.sori_discipline import (
    analyze_entry_discipline,
    format_entry_guidance,
    review_trade_discipline,
)


def _df(rows):
    return pd.DataFrame(
        rows,
        columns=["Open", "High", "Low", "Close", "Volume"],
        index=pd.date_range("2026-01-01", periods=len(rows), freq="D"),
    )


def test_bottom_volume_is_observation_not_entry_certainty():
    data = _df(
        [(100, 102, 98, 100, 1000)] * 20
        + [(100, 105, 96, 101, 3500)]
    )

    out = analyze_entry_discipline(data, {"stock_diff": 1.0})

    text = format_entry_guidance(out)
    assert "관심" in text or "관찰" in text
    assert out["flags"]["observe_only"] is True


def test_breakout_with_volume_is_positive_but_still_needs_close_check():
    base = [(100, 105, 98, 102, 1000)] * 20
    data = _df(base + [(105, 111, 103, 110, 3000)])

    out = analyze_entry_discipline(data, {"stock_diff": 7.8})

    assert any("전고점" in p for p in out["positives"])
    assert out["flags"]["needs_breakout"] is False


def test_limit_like_move_mentions_short_profit_discipline():
    data = _df([(100, 102, 98, 100, 1000)] * 20 + [(120, 130, 119, 129, 6000)])

    out = analyze_entry_discipline(data, {"stock_diff": 29.5, "is_sanghan": True})
    text = format_entry_guidance(out)

    assert "짧게 정리" in text or "+3~5%" in text
    assert out["flags"]["chasing_risk"] is True


def test_trade_review_planned_profit_exit_is_followed_plan():
    out = review_trade_discipline(
        {"side": "SELL", "price": 10500},
        {"return_pct": 4.0, "high_miss_pct": 1.5, "sold_from_low_pct": 6.0},
    )

    assert out["followed_plan"] is True
    assert "계획 수익 구간" in out["summary"]


def test_trade_review_high_greed_pullback_is_flagged():
    out = review_trade_discipline(
        {"side": "SELL", "price": 10400},
        {"return_pct": 4.0, "high_miss_pct": 7.0, "sold_from_low_pct": 2.0},
    )

    assert out["followed_plan"] is False
    assert "반납" in out["summary"]
