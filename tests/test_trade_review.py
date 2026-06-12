import pytest

from stock.trade_review import (
    calculate_sell_quality,
    normalize_execution,
    review_sell_execution,
)


def test_calculate_sell_quality_places_sell_inside_morning_range():
    out = calculate_sell_quality(
        sell_price=9500,
        window_high=10000,
        window_low=9000,
        entry_price=8000,
    )

    assert out["high_miss_pct"] == 5.0
    assert out["low_lift_pct"] == 5.56
    assert out["range_position_pct"] == 50.0
    assert out["return_pct"] == 18.75


def test_review_sell_execution_rejects_buy_side():
    with pytest.raises(ValueError, match="매도 체결"):
        review_sell_execution(
            {
                "code": "005930",
                "side": "BUY",
                "qty": 1,
                "price": 70000,
                "executed_at": "2026-04-29T09:10:00",
            },
            {"high": 72000, "low": 69000},
        )


def test_normalize_execution_accepts_korean_sell_side():
    row = normalize_execution(
        {
            "code": "005930_AL",
            "side": "매도",
            "qty": "3",
            "price": "70100",
            "executed_at": "20260429091500",
        }
    )

    assert row["stock_code"] == "005930"
    assert row["side"] == "SELL"
    assert row["qty"] == 3
    assert row["price"] == 70100.0


def test_normalize_execution_preserves_toss_trace_fields():
    row = normalize_execution(
        {
            "rec_date": "2026-06-11",
            "orderId": "ord_123",
            "trace_status": "FILLED",
            "source": "toss_order_detail",
            "code": "005930",
            "side": "SELL",
            "qty": "2",
            "price": "72100",
            "executed_at": "2026-06-12T08:07:00+09:00",
        }
    )

    assert row["rec_date"] == "2026-06-11"
    assert row["order_id"] == "ord_123"
    assert row["trace_status"] == "FILLED"
    assert row["source"] == "toss_order_detail"


def test_review_sell_execution_adds_plan_discipline_summary():
    out = review_sell_execution(
        {
            "code": "005930",
            "side": "SELL",
            "qty": 1,
            "price": 10400,
            "executed_at": "2026-04-29T09:10:00",
        },
        {"high": 10500, "low": 9800},
        entry_price=10000,
    )

    assert out["followed_plan"] is True
    assert "discipline_summary" in out
    assert "계획 수익 구간" in out["discipline_summary"]
