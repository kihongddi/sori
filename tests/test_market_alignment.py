"""합산 시장·실제 수집 구간·수급 갱신·분봉 시간·시장별 캐시를 외부 통신 없이 검사한다."""
import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stock import data, kiwoom_api as kw, krx_market as km, market_candidates as mc, v3_shadow_tracker
from telegram_bot import sender

KST = ZoneInfo("Asia/Seoul")
DAY = date(2026, 10, 28)


def blocked(*args, **kwargs):
    pytest.fail("실제 외부 조회 금지")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(kw, "_call", blocked)
    monkeypatch.setattr(kw, "_call_all", blocked)
    monkeypatch.setattr(kw, "_program_cache", {})
    monkeypatch.setattr(kw, "is_configured", lambda: True)
    monkeypatch.setattr(km, "_ADJUSTED_CACHE_PATH", tmp_path / "adjusted.json")
    monkeypatch.setattr(data, "_investor_cache", {})
    monkeypatch.setattr(data, "_TOSS_FIRST", True)
    monkeypatch.setattr(data, "_KIWOOM", True)
    monkeypatch.setattr(data.toss, "is_configured", lambda: True)
    monkeypatch.setattr(data.toss, "get_daily_investor_trading", blocked)
    monkeypatch.setattr(sender, "send_error_alert", lambda *a: False)


def frame(scope="KRX+NXT"):
    result = pd.DataFrame([[100,102,98,101,1000,100000]]*40,
                          columns=km._COLUMNS, index=pd.bdate_range(end=DAY, periods=40))
    result.attrs = {"source": "kiwoom_ka10081_AL" if scope == "KRX+NXT" else "kiwoom_ka10081_KRX",
                    "market_scope": scope, "adjusted": True, "adjustment_as_of": DAY.isoformat()}
    return result


def test_old_regular_session_cache_is_not_mislabelled_combined(monkeypatch):
    km._ADJUSTED_CACHE_PATH.write_text(json.dumps({"version": 1, "as_of": DAY.isoformat(),
        "include_as_of": False, "stocks": {"005930": {"dates": ["2026-10-27"],
        "values": [[100,102,98,101,1000,100000]], "requested_bars": 90}}}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(kw, "get_ohlcv_df", lambda code, **k: (calls.append(code) or frame()))
    frames, meta = km.get_adjusted_history(DAY, ["005930"])
    saved = json.loads(km._ADJUSTED_CACHE_PATH.read_text())
    assert calls == ["005930_AL"] and saved["version"] == 2
    assert saved["market_scope"] == frames["005930"].attrs["market_scope"] == meta["history_market_scope"] == "KRX+NXT"


def test_wrong_market_from_official_adapter_is_not_used(monkeypatch):
    monkeypatch.setattr(kw, "get_ohlcv_df", lambda *a, **k: frame("KRX"))
    frames, meta = km.get_adjusted_history(DAY, ["005930"])
    assert not frames and meta["missing"]["005930"] == "adjusted_history_invalid"


def test_live_regular_history_cannot_mix_with_combined_quote():
    _, reason = mc._candidate("005930", {}, frame("KRX"), DAY, {"market_scope": "KRX+NXT"})
    assert reason == "history_market_scope_mismatch"


def test_batches_share_collection_window_but_keep_each_response_time(monkeypatch):
    def fetch(api, path, params, **kwargs):
        return [{"stk_cd": code, "dt": "20261028", "cntr_tm": "150000",
                 "cur_prc": "101", "open_pric": "100", "high_pric": "102", "low_pric": "98",
                 "trde_qty": "1000", "trde_prica": "1", "cntr_str": "120"}
                for code in params["stk_cd"].split("|")]
    monkeypatch.setattr(kw, "_call_all", fetch)
    quotes = kw.get_market_snapshots([f"{n:06}" for n in range(51)])
    assert len(quotes) == 51
    assert len({r["collection_started_at"] for r in quotes.values()}) == 1
    assert len({r["collection_completed_at"] for r in quotes.values()}) == 1
    for quote in quotes.values():
        assert quote["collection_started_at"] <= quote["received_at"] <= quote["collection_completed_at"]
        assert quote["time"] == "150000"  # 조회 시각을 체결 시각에 덮지 않는다.


def daily(**changes):
    return {"date": DAY.isoformat(), "foreign": 0, "inst": -2, "indiv": None,
            "unit": "주", "period_days": 1, "market_scope": "KRX+NXT", **changes}


def test_recommendation_refreshes_flow_instead_of_reusing_recent_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(data.toss, "get_daily_investor_trading", lambda *a: (calls.append(a) or daily(foreign=len(calls))))
    first = data.get_investor_trading_raw("005930", 1, day=DAY)
    cached = data.get_investor_trading_raw("005930", 1, day=DAY)
    refreshed = data.get_investor_trading_raw("005930", 1, day=DAY, refresh=True)
    assert first == cached and len(calls) == 2 and refreshed["foreign"] == 2
    assert refreshed["received_at"] and refreshed.get("updated_at") is None
    assert calls[0][1] == DAY  # 서버 날짜와 다른 명시 기준일도 그대로 요청한다.


@pytest.mark.parametrize("changes", [
    {"market_scope": "KRX"}, {"date": "2000-01-01"}, {"unit": "원"}, {"period_days": 5},
    {"foreign": True}, {"foreign": 1.5}, {"foreign": float("inf")},
    {"updated_at": "invalid"}, {"updated_at": "2026-10-28T15:00:00"},
    {"updated_at": "2099-01-01T00:00:00+09:00"},
])
def test_invalid_daily_flow_uses_verified_backup(monkeypatch, changes):
    monkeypatch.setattr(data.toss, "get_daily_investor_trading", lambda *a: daily(**changes))
    monkeypatch.setattr(kw, "get_daily_investor_trading", lambda *a: daily(source="backup"))
    result = data.get_investor_trading_raw("005930", 1, day=DAY)
    assert result["source"] == "backup" and result["foreign"] == 0 and result["indiv"] is None


def test_provider_update_time_is_preserved_separately_from_receive_time(monkeypatch):
    stamp = "2026-10-28T15:36:09+09:00"
    monkeypatch.setattr(data.toss, "get_daily_investor_trading", lambda *a: daily(updated_at=stamp, update_time_basis="whole_record"))
    result = data.get_investor_trading_raw("005930", 1, day=DAY, refresh=True)
    assert result["updated_at"] == stamp and result["received_at"] != stamp
    assert result["update_time_basis"] == "whole_record"


def test_completed_minute_prices_match_despite_different_timestamp_meaning(monkeypatch):
    target = datetime(2026,10,28,19,40,tzinfo=KST)
    monkeypatch.setattr(data.toss, "get_minute_chart_for_date", lambda *a: [
        {"time": "2026-10-28T19:40:00+09:00", "close": 100},
        {"time": "2026-10-28T19:41:00+09:00", "close": 999},
        {"time": "2026-10-27T19:40:00+09:00", "close": 888}])
    assert data.get_price_at_kst_hhmm("005930", target) == 100
    monkeypatch.setattr(data, "_TOSS_FIRST", False)
    def minute(code, **kwargs):
        assert code == "005930_AL"
        return ([{"time": "20261028193900", "close": 100},
                {"time": "20261028194000", "close": 999},
                {"time": "20261027193900", "close": 888}], "Y", "unused")
    monkeypatch.setattr(kw, "get_minute_chart_page", minute)
    assert data.get_price_at_kst_hhmm("005930", target) == 100


def test_minute_paging_stops_as_soon_as_target_bar_is_present(monkeypatch):
    monkeypatch.setattr(data, "_TOSS_FIRST", False)
    calls = []
    def fetch(code, **kwargs):
        calls.append(kwargs)
        return ([{"time": "20261028194000", "close": 999}], "Y", "p2") if len(calls)==1 else (
            [{"time": "20261028193900", "close": 100}], "Y", "must-not-fetch")
    monkeypatch.setattr(kw, "get_minute_chart_page", fetch)
    assert data.get_price_at_kst_hhmm("005930", datetime(2026,10,28,19,40,tzinfo=KST)) == 100
    assert len(calls) == 2 and calls[1]["next_key"] == "p2"


def test_iso_utc_minute_is_converted_to_korean_date():
    assert data._extract_ymd_hhmm("2026-10-27T23:01:00Z") == ("20261028", 801)


def test_wrong_day_minutes_are_not_used_as_target_day(monkeypatch):
    monkeypatch.setattr(data.toss, "get_minute_chart_for_date", lambda *a: [{"time": "2026-10-27T19:40:00+09:00", "close": 888}])
    monkeypatch.setattr(data, "_KIWOOM", False)
    assert data.get_price_at_kst_hhmm("005930", datetime(2026,10,28,19,40,tzinfo=KST)) is None


def test_program_cache_is_keyed_by_market_exchange_and_day(monkeypatch):
    calls = []
    def fetch(api, path, params, **kwargs):
        calls.append(params)
        code = "005930" if params["mrkt_tp"] == "P00101" else "086520"
        return [{"stk_cd": code+"_AL", "buy_cntr_qty": "1.005", "sel_cntr_qty": "1",
                 "buy_cntr_amt": "10", "sel_cntr_amt": "9.5", "netprps_prica": "0.5", "all_trde_rt": "12.5"}]
    monkeypatch.setattr(kw, "_call_all", fetch)
    first = kw.get_program_trading_for_code("005930_AL", "KOSPI", day=DAY)
    second = kw.get_program_trading_for_code("086520", "KOSDAQ", day=DAY)
    assert first["code"] == "005930" and second["code"] == "086520"
    assert first["buy_qty"] == 1005 and first["net_amt"] == 500000
    assert first["amount_unit"] == "원" and first["market_scope"] == "KRX+NXT"
    kw.get_program_trading_for_code("005930", "KOSPI", day=DAY)
    assert len(calls) == 2
    kw.get_program_trading_daily("P00101", "1", day=DAY)
    kw.get_program_trading_daily("P00101", day=DAY+timedelta(days=1))
    assert len(calls) == 4


def test_recommendation_program_fetch_reuses_only_after_collection_start(monkeypatch):
    clock = [100.0]
    calls = []
    monkeypatch.setattr(kw._time, "time", lambda: clock[0])
    monkeypatch.setattr(kw, "_call_all", lambda *a, **k: (calls.append(1) or []))
    kw.get_program_trading_daily(day=DAY)
    clock[0] = 200.0
    cutoff = datetime.fromtimestamp(150, KST)
    kw.get_program_trading_daily(day=DAY, not_before=cutoff)
    kw.get_program_trading_daily(day=DAY, not_before=cutoff)
    assert len(calls) == 2  # 빈 결과도 같은 작업에서 매번 다시 조회하지 않는다.


def test_shadow_does_not_turn_missing_flow_into_zero():
    pick = v3_shadow_tracker._compact_pick({"stock_code":"005930", "current_price":100,
        "inv_foreign":0, "inv_inst":None, "inv_indiv":None, "program_net":None,
        "investor_flow":{"updated_at":"2026-10-28T15:36:09+09:00"}})
    assert pick["inv_foreign"] == 0 and pick["inv_inst"] is None and pick["inv_indiv"] is None
    assert pick["program_net"] is None and pick["investor_flow"]["updated_at"]
