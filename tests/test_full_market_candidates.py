"""전 시장 누락·종목 유형·선착순 제거·과거 자료 재사용을 외부 호출 없이 검사한다."""
from copy import deepcopy
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stock import kiwoom_api as kw, krx_market as km, market_candidates as mc, theme_mapper as tm


@pytest.fixture(autouse=True)
def no_network(monkeypatch, tmp_path):
    monkeypatch.setattr(km, "_CACHE_PATH", tmp_path / "market_history.json")
    monkeypatch.setattr(km, "KRX_API_KEY", "test-only")
    monkeypatch.setattr(km.time, "sleep", lambda _: None)
    def blocked(*args, **kwargs):
        pytest.fail("이 검사는 실제 API를 호출하면 안 됩니다")
    monkeypatch.setattr(km.requests, "get", blocked)
    monkeypatch.setattr(kw, "_call_all", blocked)
    monkeypatch.setattr(kw, "get_stock_master", blocked)
    monkeypatch.setattr(mc, "get_adjusted_history", lambda day, codes, **kwargs:
                        (mc.get_history(day)[0], {"missing": {}, "adjustment_as_of": day.isoformat()}))


def master(code, market="KOSPI", security="주권", kind="보통주", name="시험", sector=""):
    return {"ISU_SRT_CD": code, "ISU_ABBRV": name, "MKT_TP_NM": market,
            "SECUGRP_NM": security, "KIND_STKCERT_TP_NM": kind, "SECT_TP_NM": sector}


def frame(day=date(2026, 10, 19), count=90):
    index = pd.bdate_range(end=day, periods=count)
    close = [100 + i for i in range(count)]
    return pd.DataFrame({"Open": close, "High": [x+2 for x in close], "Low": [x-2 for x in close],
                         "Close": close, "Volume": [100000]*count, "Value": [1000000000]*count}, index=index)


def test_all_markets_and_preferred_are_kept_without_size_limit(monkeypatch):
    rows = [master(f"{n:06}") for n in range(1, 1202)]
    rows += [master("005935", kind="구형우선주", name="삼성전자우"),
             master("138040", name="메리츠금융지주"),
             master("900001", security="외국주권"),
             master("950001", security="주식예탁증권"),
             master("800100", security="부동산투자회사"),
             master("800101", security="주권", sector="SPAC(소속부없음)"),
             master("800102", security="ETF")]
    monkeypatch.setattr(km, "_request", lambda api, day: rows if api=="stk_isu_base_info" else [master("999999","KOSDAQ")])
    members, coverage = km.get_universe(date(2026,10,19))
    assert len(members) > 1200 and "999999" in members and "005935" in members
    assert "138040" in members and "900001" in members and "950001" in members
    assert set(coverage["excluded"]) == {"800100","800101","800102"}


def test_no_market_or_empty_success_response_is_not_full_success(monkeypatch):
    monkeypatch.setattr(km, "_request", lambda api, day: [master("005930")] if api=="stk_isu_base_info" else [])
    with pytest.raises(km.MarketDataError, match="KOSDAQ"):
        km.get_universe(date(2026,10,19))


def test_history_reuses_cache_and_does_not_use_future_dates(monkeypatch):
    calls=[]
    def daily(day):
        calls.append(day)
        return {"005930":[100,102,98,101,100,10100]}
    monkeypatch.setattr(km, "_daily_rows", daily)
    frames, meta=km.get_history(date(2026,10,19), bars=2)
    assert meta["history_days"]==2 and frames["005930"].index.max().date()==date(2026,10,19)
    assert len(calls)==2
    again, meta=km.get_history(date(2026,10,19), bars=2)
    assert meta["downloaded_days"]==0 and len(calls)==2
    before, _=km.get_history(date(2026,10,16), bars=2)
    assert before["005930"].index.max().date()==date(2026,10,16)
    assert len(calls)==3


def test_corrupt_cache_is_preserved(monkeypatch):
    km._CACHE_PATH.write_text("{broken",encoding="utf-8")
    with pytest.raises(km.MarketDataError, match="캐시"):
        km.get_history(date(2026,10,19),bars=2)
    assert km._CACHE_PATH.read_text()=="{broken"


def test_daily_data_checks_market_coverage_and_date(monkeypatch):
    row={"BAS_DD":"20261019","ISU_CD":"005930","TDD_OPNPRC":"100","TDD_HGPRC":"110",
         "TDD_LWPRC":"90","TDD_CLSPRC":"105","ACC_TRDVOL":"100","ACC_TRDVAL":"10000"}
    monkeypatch.setattr(km,"_request",lambda api, day:[row] if api=="stk_bydd_trd" else [])
    with pytest.raises(km.MarketDataError,match="한쪽"):
        km._daily_rows(date(2026,10,19))
    with pytest.raises(km.MarketDataError,match="기준일"):
        km._daily_rows(date(2026,10,20))


def test_kiwoom_batches_all_codes_and_converts_million_won(monkeypatch):
    calls=[]
    def fetch(api,endpoint,body,list_key):
        assert api=="ka10095" and endpoint=="/api/dostk/stkinfo" and list_key=="atn_stk_infr"
        codes=body["stk_cd"].split("|");calls.append(codes)
        assert all(code.endswith("_AL") for code in codes)
        return [{"stk_cd":code,"cur_prc":"-100","open_pric":"90","high_pric":"105","low_pric":"85",
                 "base_pric":"95","trde_qty":"1000","trde_prica":"12","dt":"20261020","cntr_tm":"153000"} for code in codes]
    monkeypatch.setattr(kw,"_call_all",fetch)
    result=kw.get_market_snapshots([f"{i:06}" for i in range(130)])
    assert len(result)==130 and list(map(len,calls))==[50,50,30]
    assert result["000000"]["Value"]==12000000 and result["000000"]["Close"]==100
    assert result["000000"]["execution_strength"] is None
    assert datetime.fromisoformat(result["000000"]["received_at"]).tzinfo is not None
    assert result["000000"]["time"] == "153000"


def test_whole_market_source_returns_more_than_160_before_final_merge(monkeypatch):
    members={f"{n:06}":{"name":str(n),"stock_code":f"{n:06}"} for n in range(270)}
    frames={code:frame() for code in members}
    monkeypatch.setattr(mc,"get_history",lambda *a,**k:(frames,{"history_end":"2026-10-19"}))
    monkeypatch.setattr(mc,"get_universe",lambda day:(members,{"listed":270,"listed_by_market":{"KOSPI":200,"KOSDAQ":70},"excluded":{}}))
    rows, coverage=mc.collect_market_candidates(date(2026,10,19))
    assert len(rows)==270 and coverage["valid"]==270
    assert not coverage["missing"]


def test_candidate_does_not_look_at_tomorrow_or_hide_bad_snapshot_date():
    f=frame()
    base,reason=mc._candidate("005930",{},f,date(2026,10,19),None)
    assert not reason
    future=f.copy();future.loc[pd.Timestamp("2026-10-20")]=[999,1000,998,999,100,99900]
    same,_=mc._candidate("005930",{},future,date(2026,10,19),None)
    assert same==base
    wrong={"date":"20261016"}
    assert mc._candidate("005930",{},f,date(2026,10,20),wrong)[1]=="snapshot_date_mismatch"


def test_final_limit_is_score_based_not_arrival_or_source_count(monkeypatch):
    market=[{"stock_code":f"{n:06}","name":str(n),"candidate_pre_score":n,"trading_value":1,
             "candidate_source":"market","candidate_sources":["market"],"theme":""} for n in range(250)]
    monkeypatch.setattr(tm,"_market_broad_candidates_today",lambda:list(reversed(market)))
    monkeypatch.setattr(tm,"get_top_theme_stocks",lambda **kw:[{"stock_code":"000249","theme":"테마A","theme_diff":3,
                         "candidate_source":"theme","candidate_sources":["theme"]},
                         {"stock_code":"999999","theme":"시장 명단 밖","candidate_sources":["theme"]}])
    monkeypatch.setattr(tm,"_volume_candidates",lambda:[{"stock_code":"000249","candidate_sources":["volume_surge"]}])
    rows=tm.get_broad_swing_candidates(themes=[{"keyword":"테마A"}])
    assert len(rows)==160 and rows[0]["stock_code"]=="000249" and rows[-1]["stock_code"]=="000090"
    assert set(rows[0]["candidate_sources"])=={"market","theme","volume_surge"}
    assert rows[0]["theme"]=="테마A" and "999999" not in {x["stock_code"] for x in rows}
    market.reverse()
    again=tm.get_broad_swing_candidates(themes=[{"keyword":"테마A"}])
    assert rows==again


def test_same_stock_collects_multiple_themes_without_extra_slots():
    rows=tm._dedupe_candidates([
        {"stock_code":"005930","candidate_pre_score":70,"theme":"반도체","theme_diff":3,"candidate_sources":["market"]},
        {"stock_code":"005930","theme":"AI","theme_diff":4,"candidate_sources":["theme"]}],limit=160)
    assert len(rows)==1 and rows[0]["candidate_themes"]==["AI","반도체"]


def test_live_query_keeps_missing_and_new_listings_visible(monkeypatch):
    fixed=datetime(2026,10,20,19,40,tzinfo=ZoneInfo("Asia/Seoul"))
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return fixed if tz is None else fixed.astimezone(tz)
    monkeypatch.setattr(mc,"datetime",Clock)
    members={"000001":{"name":"하나","market":"KOSPI"},"000002":{"name":"둘","market":"KOSDAQ"}}
    frames={code:frame() for code in members}
    monkeypatch.setattr(mc,"get_history",lambda *a,**k:(frames,{"history_end":"2026-10-19"}))
    monkeypatch.setattr(mc,"get_universe",lambda day:(members,{"listed":2,"listed_by_market":{"KOSPI":1,"KOSDAQ":1},"excluded":{}}))
    current={"000001":{"market":"거래소"},"000002":{"market":"코스닥"},"000003":{"market":"코스닥"}}
    monkeypatch.setattr(kw,"get_stock_master",lambda **kwargs:current)
    good={"date":"20261020","time":"193900","Open":190,"High":192,"Low":188,"Close":190,
          "Volume":100000,"Value":19000000,"base_price":189,"source":"ka10095_AL", "execution_strength":100}
    monkeypatch.setattr(kw,"get_market_snapshots",lambda codes:{"000001":good,"000002":{**good,"date":"20261019"}})
    rows,coverage=mc.collect_market_candidates()
    assert len(rows)==1 and rows[0]["candidate_price_timestamp"]=="2026-10-20T19:39:00+09:00"
    assert coverage["missing"]=={"000003":"new_or_unclassified_listing","000002":"snapshot_date_mismatch"}
    monkeypatch.setattr(kw,"get_market_snapshots",lambda codes:{"000001":good})
    with pytest.raises(km.MarketDataError,match="KOSDAQ"):
        mc.collect_market_candidates()


def test_api_throttle_does_not_hammer_krx(monkeypatch):
    class Response:
        status_code=429
    calls=[]
    monkeypatch.setattr(km.requests,"get",lambda *a,**kw:calls.append(1) or Response())
    with pytest.raises(km.MarketDataError,match="한도"):
        km._request("stk_bydd_trd",date(2026,10,19))
    assert calls==[1]


def test_theme_constituent_collection_keeps_second_theme(monkeypatch):
    monkeypatch.setattr(tm,"_fetch_theme_constituents",lambda theme:([{"code":"005930","name":"삼성전자"}],"kiwoom"))
    rows=[]
    tm._append_theme_stocks([{"keyword":"반도체","diff":3},{"keyword":"AI","diff":4}],
                            stocks_per_theme=10,seen_codes=set(),result=rows)
    assert len(rows)==1 and rows[0]["candidate_themes"]==["AI","반도체"]


@pytest.mark.parametrize("column,value", [
    ("Close", float("inf")), ("Close", -1),
    ("Volume", -100), ("Value", -100),
])
def test_invalid_historical_numbers_do_not_get_normal_candidate_score(column, value):
    broken = frame().astype(float)
    broken.loc[broken.index[10], column] = value
    item, reason = mc._candidate("005930", {}, broken, date(2026, 10, 19), None)
    assert item is None and reason == "history_numbers_invalid"


@pytest.mark.parametrize("time", [None, "", "not-a-time", "256100"])
def test_missing_or_invalid_trade_time_returns_reason_instead_of_crashing(time):
    item, reason = mc._candidate("005930", {}, frame(), date(2026, 10, 20),
                                 {"date": "20261020", "time": time})
    assert item is None and reason == "snapshot_time_missing"


def test_history_column_order_does_not_swap_snapshot_price_and_volume(monkeypatch):
    fixed = datetime(2026, 10, 20, 19, 40, tzinfo=ZoneInfo("Asia/Seoul"))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed
    monkeypatch.setattr(mc, "datetime", Clock)
    snapshot = {"date": "20261020", "time": "153000", "received_at": fixed.isoformat(),
                "Open": 190, "High": 192, "Low": 188, "Close": 191,
                "Volume": 200000, "Value": 38000000, "base_price": 189,
                "source": "ka10095_AL", "market_scope": "KRX+NXT", "execution_strength": 100}
    normal, _ = mc._candidate("005930", {}, frame(), fixed.date(), snapshot)
    reversed_columns, reason = mc._candidate("005930", {}, frame().iloc[:, ::-1], fixed.date(), snapshot)
    assert not reason and normal == reversed_columns
    assert normal["candidate_price_timestamp"] == "2026-10-20T15:30:00+09:00"
    assert normal["candidate_received_at"] == fixed.isoformat()
    assert normal["candidate_market_scope"] == "KRX+NXT"


@pytest.mark.parametrize("field,value", [("Close", float("inf")), ("Volume", "broken"), ("base_price", float("nan"))])
def test_invalid_snapshot_numbers_have_a_clear_missing_reason(monkeypatch, field, value):
    fixed = datetime(2026, 10, 20, 19, 40, tzinfo=ZoneInfo("Asia/Seoul"))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed
    monkeypatch.setattr(mc, "datetime", Clock)
    snapshot = {"date": "20261020", "time": "193900", "Open": 190, "High": 192,
                "Low": 188, "Close": 190, "Volume": 100000, "Value": 19000000,
                "base_price": 189, "source": "ka10095_AL", "execution_strength": 100, field: value}
    item, reason = mc._candidate("005930", {}, frame(), fixed.date(), snapshot)
    assert item is None and reason == "snapshot_numbers_invalid"


def test_duplicate_history_dates_and_missing_columns_are_not_normal_data():
    broken = frame()
    broken.index = pd.DatetimeIndex([broken.index[0]] * len(broken))
    assert mc._candidate("005930", {}, broken, date(2026, 10, 19), None)[1] == "history_dates_invalid"
    assert mc._candidate("005930", {}, frame().drop(columns="Volume"), date(2026, 10, 19), None)[1] == "history_fields_missing"


@pytest.mark.parametrize("text,expected", [
    ("14,458백만", 14458000000), ("753억원", 75300000000),
    ("7,527,020만원", 75270200000), ("1조 5,656억", 1565600000000),
])
def test_existing_quote_fallback_can_parse_korean_amount_units(text, expected):
    from stock.screener import _parse_trading_value
    assert _parse_trading_value(text) == expected


def test_known_closed_days_are_not_queried_again_between_cached_days(monkeypatch):
    calls = []
    def daily(day):
        calls.append(day)
        return {"005930": [100, 102, 98, 101, 100, 10100]}
    monkeypatch.setattr(km, "_daily_rows", daily)
    frames, _ = km.get_history(date(2026, 10, 12), bars=2)
    # 10/9 한글날과 주말을 건너뛴다.
    assert calls == [date(2026, 10, 12), date(2026, 10, 8)]
    assert list(frames["005930"].index.date) == [date(2026, 10, 8), date(2026, 10, 12)]
    km.get_history(date(2026, 10, 12), bars=2)
    assert len(calls) == 2


def test_unpublished_trading_day_is_retried_not_saved_as_a_holiday(monkeypatch):
    calls = []
    ready = False
    def daily(day):
        calls.append(day)
        return {} if day == date(2026, 10, 20) and not ready else {"005930": [100, 102, 98, 101, 100, 10100]}
    monkeypatch.setattr(km, "_daily_rows", daily)
    _, first = km.get_history(date(2026, 10, 20), bars=2)
    assert first["history_end"] == "2026-10-19"
    ready = True
    _, second = km.get_history(date(2026, 10, 20), bars=2)
    assert second["history_end"] == "2026-10-20"
    assert calls.count(date(2026, 10, 20)) == 2


def test_full_market_missing_strength_is_reported_but_normal_no_trade_is_not(monkeypatch):
    from telegram_bot import sender
    fixed = datetime(2026, 10, 20, 19, 40, tzinfo=ZoneInfo("Asia/Seoul"))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed
    monkeypatch.setattr(mc, "datetime", Clock)
    members = {code: {"name": code, "market": market} for code, market in
               (("000001", "KOSPI"), ("000002", "KOSDAQ"), ("000003", "KOSDAQ"))}
    monkeypatch.setattr(mc, "get_history", lambda *a, **k: ({code: frame() for code in members}, {"history_end": "2026-10-19"}))
    monkeypatch.setattr(mc, "get_universe", lambda day: (members, {"listed": 3, "listed_by_market": {"KOSPI": 1, "KOSDAQ": 2}, "excluded": {}}))
    monkeypatch.setattr(kw, "get_stock_master", lambda **kwargs: members)
    snapshot = {"date": "20261020", "time": "193900", "Open": 190, "High": 192, "Low": 188,
                "Close": 190, "Volume": 100000, "Value": 19000000, "base_price": 189,
                "source": "ka10095_AL", "execution_strength": 100}
    monkeypatch.setattr(kw, "get_market_snapshots", lambda codes: {
        "000001": snapshot, "000002": {**snapshot, "execution_strength": None},
        "000003": {**snapshot, "Volume": 0}})
    issues = []
    scope = sender.begin_recommendation_issues(issues)
    try:
        rows, coverage = mc.collect_market_candidates()
    finally:
        sender.end_recommendation_issues(scope)
    assert [row["stock_code"] for row in rows] == ["000001"]
    assert coverage["missing_counts"] == {"execution_strength_unavailable": 1, "no_trades_or_price": 1}
    assert len(issues) == 1 and issues[0]["reason"] == "체결강도 미수신"
    assert issues[0]["targets"] == ["000002(000002)"]
