from datetime import date, datetime

from stock import toss_order_tracker as tracker


def test_watchlist_includes_ai_held_candidates(monkeypatch):
    seen = {}

    def fake_get_recommendations_by_date(day, *, include_held=False):
        seen["include_held"] = include_held
        return [
            {"code": "088910", "name": "동우팜투테이블", "ai_verdict": "held"},
            {"code": "136480", "name": "하림", "ai_verdict": "approved"},
        ]

    monkeypatch.setattr("stock.backtest.get_recommendations_by_date", fake_get_recommendations_by_date)

    out = tracker.build_recommended_sell_watchlist("2026-06-11")

    assert seen["include_held"] is True
    assert set(out) == {"088910", "136480"}


def test_poll_tracks_only_recommended_sell_orders(monkeypatch, tmp_path):
    monkeypatch.setattr(tracker, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(tracker, "is_market_day", lambda dt: True)
    monkeypatch.setattr(tracker, "_previous_market_day", lambda day: date(2026, 6, 11))
    monkeypatch.setattr(
        tracker,
        "build_recommended_sell_watchlist",
        lambda rec_date: {
            "005930": {"code": "005930", "name": "삼성전자"},
            "000660": {"code": "000660", "name": "SK하이닉스"},
        },
    )
    recorded = []
    monkeypatch.setattr(tracker, "record_execution", lambda payload: recorded.append(payload) or 1)

    class _Toss:
        @staticmethod
        def is_configured():
            return True

        @staticmethod
        def get_open_orders():
            return [
                {
                    "orderId": "sell-1",
                    "symbol": "005930",
                    "side": "SELL",
                    "status": "PARTIAL_FILLED",
                    "orderedAt": "2026-06-12T08:03:00+09:00",
                    "execution": {
                        "filledQuantity": "3",
                        "averageFilledPrice": "72100",
                        "commission": "10",
                        "tax": "1",
                        "filledAt": "2026-06-12T08:04:00+09:00",
                    },
                },
                {"orderId": "buy-1", "symbol": "000660", "side": "BUY", "execution": {}},
                {"orderId": "sell-other", "symbol": "035420", "side": "SELL", "execution": {}},
            ]

        @staticmethod
        def get_order(order_id):
            return {
                "orderId": order_id,
                "symbol": "005930",
                "side": "SELL",
                "status": "FILLED",
                "orderedAt": "2026-06-12T08:03:00+09:00",
                "execution": {
                    "filledQuantity": "3",
                    "averageFilledPrice": "72100",
                    "commission": "10",
                    "tax": "1",
                    "filledAt": "2026-06-12T08:04:00+09:00",
                },
            }

    monkeypatch.setattr("stock.toss_api.is_configured", _Toss.is_configured)
    monkeypatch.setattr("stock.toss_api.get_open_orders", _Toss.get_open_orders)
    monkeypatch.setattr("stock.toss_api.get_order", _Toss.get_order)

    out = tracker.poll_recommended_sell_orders(datetime(2026, 6, 12, 8, 5))

    assert out["captured"] == 1
    assert out["watching"] == 2
    assert {p["order_id"] for p in recorded} == {"sell-1"}
    assert all(p["side"] == "SELL" for p in recorded)


def test_mark_auto_trace_failures_does_not_create_execution(monkeypatch, tmp_path):
    monkeypatch.setattr(tracker, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(
        tracker,
        "backfill_closed_recommended_sell_orders",
        lambda rec_date: {"rec_date": rec_date, "captured": 0, "updated": 0},
    )
    monkeypatch.setattr(
        tracker,
        "build_recommended_sell_watchlist",
        lambda rec_date: {"005930": {"code": "005930", "name": "삼성전자"}},
    )
    monkeypatch.setattr(tracker, "get_sell_execution_for_recommendation", lambda rec_date, code: None)

    failures = tracker.mark_auto_trace_failures_for_rec_date("2026-06-11")

    assert failures == [
        {
            "rec_date": "2026-06-11",
            "code": "005930",
            "name": "삼성전자",
            "market_tag": "[KRX]",
            "reason": "No Toss SELL orderId captured in OPEN or CLOSED orders before noon feedback.",
        }
    ]
    assert tracker.get_trace_state_for_symbol("2026-06-11", "005930")["status"] == "AUTO_TRACE_FAILED"


def test_backfill_closed_orders_records_recommended_sell(monkeypatch, tmp_path):
    monkeypatch.setattr(tracker, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(
        tracker,
        "build_recommended_sell_watchlist",
        lambda rec_date: {
            "005930": {"code": "005930", "name": "삼성전자"},
            "000660": {"code": "000660", "name": "SK하이닉스"},
        },
    )
    recorded = []
    monkeypatch.setattr(tracker, "record_execution", lambda payload: recorded.append(payload) or 1)

    class _Toss:
        @staticmethod
        def is_configured():
            return True

        @staticmethod
        def get_closed_orders(symbol=None, from_date=None, to_date=None, limit=100):
            if symbol == "005930":
                return [
                    {
                        "orderId": "closed-sell-1",
                        "symbol": "005930",
                        "side": "SELL",
                        "status": "FILLED",
                        "orderedAt": "2026-06-12T09:01:00+09:00",
                        "execution": {
                            "filledQuantity": "3",
                            "averageFilledPrice": "72100",
                            "commission": "10",
                            "tax": "1",
                            "filledAt": "2026-06-12T09:02:00+09:00",
                        },
                    },
                    {"orderId": "closed-buy-1", "symbol": "005930", "side": "BUY", "execution": {}},
                ]
            return []

        @staticmethod
        def get_order(order_id):
            return {
                "orderId": order_id,
                "symbol": "005930",
                "side": "SELL",
                "status": "FILLED",
                "orderedAt": "2026-06-12T09:01:00+09:00",
                "execution": {
                    "filledQuantity": "3",
                    "averageFilledPrice": "72100",
                    "commission": "10",
                    "tax": "1",
                    "filledAt": "2026-06-12T09:02:00+09:00",
                },
            }

    monkeypatch.setattr("stock.toss_api.is_configured", _Toss.is_configured)
    monkeypatch.setattr("stock.toss_api.get_closed_orders", _Toss.get_closed_orders)
    monkeypatch.setattr("stock.toss_api.get_order", _Toss.get_order)

    out = tracker.backfill_closed_recommended_sell_orders("2026-06-11", trade_date=date(2026, 6, 12))

    assert out["captured"] == 1
    assert out["updated"] == 1
    assert [p["order_id"] for p in recorded] == ["closed-sell-1"]
    state = tracker.get_trace_state_for_symbol("2026-06-11", "005930")
    assert state["status"] == "OFFICIAL_SELL_EXECUTION_RECORDED"
    assert state["capturedSource"] == "closed_orders"


def test_backfill_closed_orders_records_recommended_buy(monkeypatch, tmp_path):
    monkeypatch.setattr(tracker, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(
        tracker,
        "build_recommended_sell_watchlist",
        lambda rec_date: {
            "005290": {"code": "005290", "name": "동진쎄미켐"},
        },
    )
    recorded = []
    monkeypatch.setattr(tracker, "record_execution", lambda payload: recorded.append(payload) or 1)

    class _Toss:
        @staticmethod
        def is_configured():
            return True

        @staticmethod
        def get_closed_orders(symbol=None, from_date=None, to_date=None, limit=100):
            assert str(from_date) == "2026-06-12"
            assert str(to_date) == "2026-06-15"
            return [
                {
                    "orderId": "closed-buy-1",
                    "symbol": "005290",
                    "side": "BUY",
                    "status": "FILLED",
                    "orderedAt": "2026-06-12T19:59:00+09:00",
                    "execution": {
                        "filledQuantity": "10",
                        "averageFilledPrice": "59800",
                        "commission": "0",
                        "tax": "0",
                        "filledAt": "2026-06-12T19:59:01+09:00",
                    },
                }
            ]

        @staticmethod
        def get_order(order_id):
            return {
                "orderId": order_id,
                "symbol": "005290",
                "side": "BUY",
                "status": "FILLED",
                "orderedAt": "2026-06-12T19:59:00+09:00",
                "execution": {
                    "filledQuantity": "10",
                    "averageFilledPrice": "59800",
                    "commission": "0",
                    "tax": "0",
                    "filledAt": "2026-06-12T19:59:01+09:00",
                },
            }

    monkeypatch.setattr("stock.toss_api.is_configured", _Toss.is_configured)
    monkeypatch.setattr("stock.toss_api.get_closed_orders", _Toss.get_closed_orders)
    monkeypatch.setattr("stock.toss_api.get_order", _Toss.get_order)

    out = tracker.backfill_closed_recommended_sell_orders("2026-06-12", trade_date=date(2026, 6, 15))

    assert out["captured"] == 1
    assert out["updated"] == 1
    assert recorded[0]["side"] == "BUY"
    assert recorded[0]["qty"] == 10
    assert recorded[0]["price"] == 59800
