from stock import data


def test_is_nxt_eligible_reads_toss_korean_market_detail(monkeypatch):
    monkeypatch.setattr(data, "_TOSS_FIRST", True)
    monkeypatch.setattr(
        data.toss,
        "get_stock_info",
        lambda code: {
            "symbol": code,
            "market": "KOSPI",
            "koreanMarketDetail": {
                "nxtSupported": True,
                "nxtTradingSuspended": False,
            },
        },
    )
    monkeypatch.setattr(data, "_load_stock_master", lambda: ({}, {}, set()))

    assert data.is_nxt_eligible("003490_AL") is True


def test_is_nxt_eligible_empty_toss_markets_falls_back_to_master(monkeypatch):
    monkeypatch.setattr(data, "_TOSS_FIRST", True)
    monkeypatch.setattr(
        data.toss,
        "get_stock_info",
        lambda code: {
            "symbol": code,
            "market": "KOSPI",
            "markets": [],
        },
    )
    monkeypatch.setattr(data, "_load_stock_master", lambda: ({}, {}, {"003490"}))

    assert data.is_nxt_eligible("003490") is True


def test_is_nxt_eligible_string_false_is_not_truthy(monkeypatch):
    monkeypatch.setattr(data, "_TOSS_FIRST", True)
    monkeypatch.setattr(
        data.toss,
        "get_stock_info",
        lambda code: {
            "symbol": code,
            "nxtSupported": "false",
        },
    )
    monkeypatch.setattr(data, "_load_stock_master", lambda: ({}, {}, {"003490"}))

    assert data.is_nxt_eligible("003490") is False
