from news import scheduler
from stock import short_squeeze


def test_next_realtime_fear_batch_rotates_without_duplicates():
    old_cursor = scheduler._realtime_fear_cursor
    old_batch_size = scheduler._REALTIME_FEAR_BATCH_SIZE
    old_loan_n = scheduler._REALTIME_FEAR_LOAN_N
    try:
        scheduler._realtime_fear_cursor = 0
        scheduler._REALTIME_FEAR_BATCH_SIZE = 3
        scheduler._REALTIME_FEAR_LOAN_N = 5
        loans = [{"code": f"{i:06d}"} for i in range(5)]

        first = scheduler._next_realtime_fear_batch(loans)
        second = scheduler._next_realtime_fear_batch(loans)

        assert [x["code"] for x in first] == ["000000", "000001", "000002"]
        assert [x["code"] for x in second] == ["000003", "000004", "000000"]
    finally:
        scheduler._realtime_fear_cursor = old_cursor
        scheduler._REALTIME_FEAR_BATCH_SIZE = old_batch_size
        scheduler._REALTIME_FEAR_LOAN_N = old_loan_n


def test_next_realtime_fear_batch_small_pool_has_no_duplicates():
    old_cursor = scheduler._realtime_fear_cursor
    old_batch_size = scheduler._REALTIME_FEAR_BATCH_SIZE
    try:
        scheduler._realtime_fear_cursor = 0
        scheduler._REALTIME_FEAR_BATCH_SIZE = 8
        loans = [{"code": "000001"}, {"code": "000002"}]

        batch = scheduler._next_realtime_fear_batch(loans)

        assert [x["code"] for x in batch] == ["000001", "000002"]
    finally:
        scheduler._realtime_fear_cursor = old_cursor
        scheduler._REALTIME_FEAR_BATCH_SIZE = old_batch_size


def test_short_squeeze_uses_injected_loans_and_scan_limit(monkeypatch):
    import pandas as pd

    def fail_if_called(*args, **kwargs):
        raise AssertionError("대차 목록은 캐시 주입값을 써야 합니다")

    def fake_price(code):
        return {"change_pct": 9.0}

    def fake_ohlcv(code, days=7):
        return pd.DataFrame({"Volume": [100, 100, 100, 100, 100, 500]})

    monkeypatch.setattr(short_squeeze, "get_securities_loan_by_stock", fail_if_called)
    monkeypatch.setattr(short_squeeze, "get_realtime_price", fake_price)
    monkeypatch.setattr(short_squeeze, "get_ohlcv", fake_ohlcv)
    monkeypatch.setattr(short_squeeze, "get_short_selling_trend", lambda code, days=5: [])

    loans = [
        {"code": "000001", "name": "A", "balance_qty": 200, "balance_amt": 0},
        {"code": "000002", "name": "B", "balance_qty": 100, "balance_amt": 0},
    ]

    out = short_squeeze.get_short_squeeze_candidates(
        top_n=3,
        loan_stocks=loans,
        scan_limit=1,
    )

    assert [x["code"] for x in out] == ["000001"]
    assert "change_pct" not in loans[0]
