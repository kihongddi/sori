from stock import kiwoom_api as kw


def test_intraday_investor_trading_map_merges_foreign_and_inst(monkeypatch):
    kw._intraday_investor_cache = None

    def fake_call_all(api_id, endpoint, data, list_key="list"):
        assert api_id == "ka10063"
        assert endpoint == "/api/dostk/mrkcond"
        assert list_key == "opmr_invsr_trde"
        if data["invsr"] == "6":
            return [
                {
                    "stk_cd": "005930_AL",
                    "stk_nm": "삼성전자",
                    "netprps_qty": "0",
                    "buy_qty": "20,000",
                    "sell_qty": "7,655",
                    "prev_pot_netprps_qty": "10,000",
                    "netprps_irds": "2,345",
                }
            ]
        if data["invsr"] == "7":
            return [
                {
                    "stk_cd": "005930_AL",
                    "stk_nm": "삼성전자",
                    "netprps_qty": "-2,000",
                    "buy_qty": "3,000",
                    "sell_qty": "5,000",
                    "prev_pot_netprps_qty": "-1,000",
                    "netprps_irds": "-1,000",
                }
            ]
        raise AssertionError(data["invsr"])

    monkeypatch.setattr(kw, "_call_all", fake_call_all)

    out = kw.get_intraday_investor_trading_map(cache_ttl_sec=0)

    assert out["005930"]["foreign"] == 12345
    assert out["005930"]["foreign_reported_net"] == 0
    assert out["005930"]["foreign_buy"] == 20000
    assert out["005930"]["inst"] == -2000
    assert out["005930"]["inst_sell"] == 5000
    assert out["005930"]["source"] == "ka10063"


def test_intraday_investor_trading_returns_zero_for_missing_code(monkeypatch):
    kw._intraday_investor_cache = None
    monkeypatch.setattr(kw, "get_intraday_investor_trading_map", lambda **_: {})

    out = kw.get_intraday_investor_trading("000001_AL")

    assert out == {"foreign": 0, "inst": 0, "indiv": 0, "source": "ka10063"}
