import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from stock import trade_review
from stock.trade_review import (
    Base,
    calculate_sell_quality,
    get_buy_execution_for_recommendation,
    get_sell_execution_for_recommendation,
    normalize_execution,
    record_manual_sell_for_recommendation,
    record_execution,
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
    assert out["gross_return_pct"] == 18.75
    assert out["return_pct"] == 18.48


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


def test_normalize_execution_keeps_only_toss_order_identity():
    row = normalize_execution(
        {
            "rec_date": "2026-06-11",
            "orderId": "ord_123",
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
    assert row["source"] == "toss"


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


def test_official_sell_execution_aggregates_multiple_orders(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'trade_review.db'}")
    local_session = sessionmaker(bind=engine)
    monkeypatch.setattr(trade_review, "_get_engine", lambda: engine)
    monkeypatch.setattr(trade_review, "SessionLocal", local_session)
    Base.metadata.create_all(engine)

    record_execution(
        {
            "rec_date": "2026-06-11",
            "order_id": "ord-a",
            "source": "toss",
            "code": "030530",
            "name": "원익홀딩스",
            "side": "SELL",
            "qty": 18,
            "price": 29800,
            "fee": 10,
            "tax": 1,
            "executed_at": "2026-06-12T09:00:32+09:00",
        }
    )
    record_execution(
        {
            "rec_date": "2026-06-11",
            "order_id": "ord-b",
            "source": "toss",
            "code": "030530",
            "name": "원익홀딩스",
            "side": "SELL",
            "qty": 2,
            "price": 29750,
            "fee": 2,
            "tax": 0,
            "executed_at": "2026-06-12T09:01:11+09:00",
        }
    )

    out = get_sell_execution_for_recommendation("2026-06-11", "030530")

    assert out["source"] == "toss"
    assert out["qty"] == 20
    assert out["price"] == 29795.0
    assert out["fee"] == 12.0
    assert out["executed_at"] == "2026-06-12T09:01:11+09:00"


def test_official_buy_execution_aggregates_multiple_orders(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'trade_review.db'}")
    local_session = sessionmaker(bind=engine)
    monkeypatch.setattr(trade_review, "_get_engine", lambda: engine)
    monkeypatch.setattr(trade_review, "SessionLocal", local_session)
    Base.metadata.create_all(engine)

    record_execution(
        {
            "rec_date": "2026-06-12",
            "order_id": "buy-a",
            "source": "toss",
            "code": "005290",
            "name": "동진쎄미켐",
            "side": "BUY",
            "qty": 15,
            "price": 59800,
            "executed_at": "2026-06-12T19:59:25+09:00",
        }
    )
    record_execution(
        {
            "rec_date": "2026-06-12",
            "order_id": "buy-b",
            "source": "toss",
            "code": "005290",
            "name": "동진쎄미켐",
            "side": "BUY",
            "qty": 20,
            "price": 60000,
            "executed_at": "2026-06-12T19:52:53+09:00",
        }
    )

    out = get_buy_execution_for_recommendation("2026-06-12", "005290")

    assert out["source"] == "toss"
    assert out["qty"] == 35
    assert out["price"] == pytest.approx(59914.2857)
    assert out["side"] == "BUY"


def test_same_manual_sell_is_stored_only_once(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'trade_review.db'}")
    monkeypatch.setattr(trade_review, "_get_engine", lambda: engine)
    monkeypatch.setattr(trade_review, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(trade_review, "_TABLES_READY", False)

    kwargs = {
        "rec_date": "2026-06-11",
        "stock_code": "005930",
        "executed_at": "2026-06-12T09:10:00+09:00",
        "price": 70000,
        "qty": 2,
        "stock_name": "삼성전자",
    }
    first = record_manual_sell_for_recommendation(**kwargs)
    second = record_manual_sell_for_recommendation(**kwargs)

    assert first == second
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM trade_executions")).scalar_one() == 1
