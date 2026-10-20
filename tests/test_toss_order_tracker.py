from datetime import date

import pytest

from stock import toss_order_tracker as tracker


def _closed_order(*, order_id, symbol, side, filled_at, fee="10", tax="0"):
    return {
        "orderId": order_id,
        "symbol": symbol,
        "side": side,
        "status": "FILLED",
        "orderedAt": filled_at,
        "execution": {
            "filledQuantity": "3",
            "averageFilledPrice": "72100",
            "commission": fee,
            "tax": tax,
            "filledAt": filled_at,
        },
    }


def test_watchlist_uses_exactly_the_recommendations_saved_after_dm(monkeypatch):
    monkeypatch.setattr(
        "scheduler.state.load_daily_recommendations",
        lambda: {
            "2026-06-11": {
                "items": [
                    {"stock_code": "088910", "name": "동우팜투테이블"},
                    {"stock_code": "136480", "name": "하림"},
                ]
            }
        },
    )
    monkeypatch.setattr(
        "stock.backtest.get_recommendations_by_date",
        lambda _day: pytest.fail("DM 저장 목록이 있으면 DB 후보로 넓히면 안 됨"),
    )

    out = tracker.build_recommended_sell_watchlist("2026-06-11")

    assert set(out) == {"088910", "136480"}


def test_watchlist_reads_nxt_market_from_saved_recommendation(monkeypatch):
    monkeypatch.setattr(
        "scheduler.state.load_daily_recommendations",
        lambda: {
            "2026-06-11": {
                "items": [
                    {"stock_code": "005930_AL", "name": "삼성전자", "trading_hours": {"nxt": True}},
                ]
            }
        },
    )

    out = tracker.build_recommended_sell_watchlist("2026-06-11")

    assert out["005930"]["market_tag"] == "[NXT]"


def test_sync_reads_closed_orders_once_and_records_matching_buy_and_sell(monkeypatch):
    monkeypatch.setattr(
        tracker,
        "build_recommended_sell_watchlist",
        lambda _rec_date: {"005930": {"code": "005930", "name": "삼성전자", "market_tag": "[KRX]"}},
    )
    calls = []
    orders = [
        _closed_order(order_id="buy-1", symbol="005930", side="BUY", filled_at="2026-06-11T15:05:00+09:00"),
        _closed_order(order_id="sell-1", symbol="005930", side="SELL", filled_at="2026-06-12T09:02:00+09:00", tax="432"),
        _closed_order(order_id="other-1", symbol="035420", side="SELL", filled_at="2026-06-12T09:02:00+09:00"),
    ]
    monkeypatch.setattr("stock.toss_api.is_configured", lambda: True)
    monkeypatch.setattr("stock.toss_api.get_closed_orders", lambda **kwargs: calls.append(kwargs) or orders)
    monkeypatch.setattr("stock.toss_api.get_commissions", lambda: [{"marketCountry": "KR", "commissionRate": "0.00015"}])
    monkeypatch.setattr("stock.toss_api.get_order", lambda _oid: pytest.fail("비용이 있으면 상세 조회하지 않음"))
    monkeypatch.setattr(tracker, "get_execution_by_order_id", lambda *_args: None)
    recorded = []
    monkeypatch.setattr(tracker, "upsert_execution", lambda row: (recorded.append(row) or len(recorded), True))

    out = tracker.sync_toss_executions_for_rec_date("2026-06-11", trade_date=date(2026, 6, 12))

    assert len(calls) == 1
    assert calls[0]["from_date"] == date(2026, 6, 11)
    assert calls[0]["to_date"] == date(2026, 6, 12)
    assert out == {"recommendation_days": 1, "orders": 3, "matched": 2, "changed": 2}
    assert {(row["order_id"], row["side"]) for row in recorded} == {("buy-1", "BUY"), ("sell-1", "SELL")}
    assert all(row["source"] == "toss" for row in recorded)


def test_zero_costs_try_detail_then_use_official_fallback(monkeypatch):
    monkeypatch.setattr(
        tracker,
        "build_recommended_sell_watchlist",
        lambda _rec_date: {"005930": {"code": "005930", "name": "삼성전자", "market_tag": "[KRX]"}},
    )
    order = _closed_order(order_id="sell-zero", symbol="005930", side="SELL", filled_at="2026-06-12T09:02:00+09:00", fee="0", tax="0")
    detail_calls = []
    monkeypatch.setattr("stock.toss_api.is_configured", lambda: True)
    monkeypatch.setattr("stock.toss_api.get_closed_orders", lambda **_kwargs: [order])
    monkeypatch.setattr("stock.toss_api.get_commissions", lambda: [])
    monkeypatch.setattr("stock.toss_api.get_order", lambda oid: detail_calls.append(oid) or order)
    monkeypatch.setattr(tracker, "get_execution_by_order_id", lambda *_args: None)
    recorded = []
    monkeypatch.setattr(tracker, "upsert_execution", lambda row: (recorded.append(row) or 1, True))

    tracker.sync_toss_executions_for_rec_date("2026-06-11", trade_date=date(2026, 6, 12))

    assert detail_calls == ["sell-zero"]
    assert recorded[0]["fee"] > 0
    assert recorded[0]["tax"] > 0


def test_already_synced_order_skips_detail_and_database_write(monkeypatch):
    monkeypatch.setattr(tracker, "build_recommended_sell_watchlist", lambda _rec_date: {"005930": {"code": "005930", "name": "삼성전자"}})
    order = _closed_order(order_id="same-order", symbol="005930", side="SELL", filled_at="2026-06-12T09:02:00+09:00", fee="0", tax="0")
    monkeypatch.setattr("stock.toss_api.is_configured", lambda: True)
    monkeypatch.setattr("stock.toss_api.get_closed_orders", lambda **_kwargs: [order])
    monkeypatch.setattr("stock.toss_api.get_commissions", lambda: [])
    monkeypatch.setattr("stock.toss_api.get_order", lambda _oid: pytest.fail("이미 반영한 주문은 상세 재조회하지 않음"))
    monkeypatch.setattr(tracker, "get_execution_by_order_id", lambda *_args: {"rec_date": "2026-06-11", "source": "toss"})
    monkeypatch.setattr(tracker, "upsert_execution", lambda _row: pytest.fail("이미 반영한 주문은 다시 쓰지 않음"))

    out = tracker.sync_toss_executions_for_rec_date("2026-06-11", trade_date=date(2026, 6, 12))

    assert out["matched"] == 1
    assert out["changed"] == 0


def test_consecutive_recommendations_do_not_steal_previous_sell():
    order = _closed_order(order_id="previous-sell", symbol="000660", side="SELL", filled_at="2026-06-22T08:03:00+09:00")
    watchlists = {
        "2026-06-19": {"000660": {"code": "000660"}},
        "2026-06-22": {"000660": {"code": "000660"}},
    }

    matched = tracker._candidate_for_order(order, rec_days=[date(2026, 6, 19), date(2026, 6, 22)], watchlists=watchlists)

    assert matched[0] == "2026-06-19"


def test_recommended_symbol_is_ignored_outside_the_strategy_window():
    watchlists = {"2026-06-11": {"005930": {"code": "005930"}}}
    before_recommendation = _closed_order(
        order_id="early-buy",
        symbol="005930",
        side="BUY",
        filled_at="2026-06-11T14:59:59+09:00",
    )
    same_day_sell = _closed_order(
        order_id="same-day-sell",
        symbol="005930",
        side="SELL",
        filled_at="2026-06-11T19:00:00+09:00",
    )

    assert tracker._candidate_for_order(
        before_recommendation,
        rec_days=[date(2026, 6, 11)],
        watchlists=watchlists,
    ) is None
    assert tracker._candidate_for_order(
        same_day_sell,
        rec_days=[date(2026, 6, 11)],
        watchlists=watchlists,
    ) is None


def test_sync_failure_stays_a_retryable_failure(monkeypatch):
    monkeypatch.setattr(tracker, "build_recommended_sell_watchlist", lambda _rec_date: {"005930": {"code": "005930", "name": "삼성전자"}})
    monkeypatch.setattr("stock.toss_api.is_configured", lambda: True)
    monkeypatch.setattr("stock.toss_api.get_closed_orders", lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("timeout")))

    with pytest.raises(tracker.TossExecutionSyncError, match="종료 주문 조회 실패"):
        tracker.sync_toss_executions_for_rec_date("2026-06-11", trade_date=date(2026, 6, 12))


@pytest.mark.parametrize("filled_at, expected", [
    ("2025-12-31T15:00:00+09:00", None),
    ("2026-01-01T15:00:00+09:00", 0.00015),
    ("2026-06-30T15:00:00+09:00", 0.00015),
    ("2026-06-30T15:00:00Z", 0.002),
    ("2026-07-01T15:00:00+09:00", 0.002),
    ("2027-01-01T15:00:00+09:00", None),
    ("invalid-date", None),
])
def test_commission_uses_decimal_ratio_for_the_execution_date(filled_at, expected):
    rows = [
        {"marketCountry": "US", "commissionRate": "0.0025"},
        {"marketCountry": "KR", "commissionRate": "0.002", "startDate": "2026-07-01", "endDate": "2026-12-31"},
        {"marketCountry": "KR", "commissionRate": "0.00015", "startDate": "2026-01-01", "endDate": "2026-06-30"},
    ]
    assert tracker._account_commission_rate(rows, filled_at) == expected


def test_missing_costs_use_historical_commission_period(monkeypatch):
    from stock import toss_api

    order = _closed_order(order_id="history", symbol="005930", side="BUY",
                          filled_at="2026-06-12T15:10:00+09:00", fee=None)
    monkeypatch.setattr(toss_api, "get_order", lambda _: order)
    _, fee, tax = tracker._complete_order_costs(toss_api, order, market_tag="[KRX]", commissions=[
        {"marketCountry": "KR", "commissionRate": "0.002", "startDate": "2026-07-01"},
        {"marketCountry": "KR", "commissionRate": "0.00015", "endDate": "2026-06-30"},
    ])
    assert fee == int(72100 * 3 * 0.00015)
    assert tax == 0


def test_incomplete_api_history_never_writes_executions(monkeypatch):
    from stock import toss_api

    monkeypatch.setattr(tracker, "build_recommended_sell_watchlist", lambda _: {"005930": {"code": "005930"}})
    monkeypatch.setattr(toss_api, "is_configured", lambda: True)
    monkeypatch.setattr(toss_api, "_request", lambda *a, **kw: {"orders": []})
    monkeypatch.setattr(tracker, "upsert_execution", lambda _: pytest.fail("불완전한 조회는 저장 금지"))
    with pytest.raises(tracker.TossExecutionSyncError):
        tracker.sync_toss_executions_for_rec_date("2026-06-11", trade_date=date(2026, 6, 12))
