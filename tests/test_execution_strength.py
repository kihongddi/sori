"""실제 체결강도 미수신을 숨기지 않고 추천·최소 추천에서 제외한다."""
from datetime import datetime

import pandas as pd
import pytest
import requests

from stock import kiwoom_api as kw, market_candidates as mc, screener, strategy_score, v3_engine


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("체결강도 검사는 실제 연결을 사용하지 않습니다")
    for method in ("get", "post", "request"):
        monkeypatch.setattr(requests, method, blocked)


@pytest.mark.parametrize("value", [None, "", "-", "broken", float("nan"), float("inf"), -1, True])
def test_missing_or_invalid_strength_is_not_zero(value):
    assert kw.parse_execution_strength(value) is None


@pytest.mark.parametrize("value,expected", [(0, 0.0), ("0.00", 0.0), ("50.00", 50.0), ("+121.17", 121.17)])
def test_real_numeric_zero_and_fifty_are_preserved(value, expected):
    assert kw.parse_execution_strength(value) == expected


def history():
    return pd.DataFrame({"Open": [190.0]*90, "High": [192.0]*90, "Low": [188.0]*90,
                         "Close": [191.0]*90, "Volume": [100000.0]*90, "Value": [19100000.0]*90},
                        index=pd.bdate_range(end="2026-10-19", periods=90))


@pytest.mark.parametrize("strength", [None, "bad", float("inf"), -5])
def test_live_candidate_with_missing_strength_does_not_enter_top_160(strength):
    snapshot = {"date": "20261020", "time": "154500", "Open": 190, "High": 192, "Low": 188,
                "Close": 191, "Volume": 100000, "Value": 19100000, "base_price": 191,
                "source": "ka10095_AL", "execution_strength": strength}
    item, reason = mc._candidate("005930", {}, history(), datetime(2026, 10, 20).date(), snapshot)
    assert item is None and reason == "execution_strength_unavailable"


@pytest.mark.parametrize("strength", [0.0, 50.0, 121.17])
def test_live_candidate_carries_actual_strength_without_replacing_it(strength):
    snapshot = {"date": "20261020", "time": "154500", "Open": 190, "High": 192, "Low": 188,
                "Close": 191, "Volume": 100000, "Value": 19100000, "base_price": 191,
                "source": "ka10095_AL", "execution_strength": strength}
    item, reason = mc._candidate("005930", {}, history(), datetime(2026, 10, 20).date(), snapshot)
    assert not reason and item["execution_strength"] == strength
    assert kw.has_trade_execution_strength(item)


@pytest.mark.parametrize("mode", ["two_way", "mixed_v2", "v3_shadow"])
@pytest.mark.parametrize("value,source", [(None, "trade_strength"), (120, "buy_ratio"), (120, "ohlcv_as_of")])
def test_missing_strength_cannot_be_rescued_into_daily_minimum(monkeypatch, mode, value, source):
    monkeypatch.setattr(screener, "enrich_stock", lambda stock, **kwargs: dict(stock))
    stock = {"stock_code": "005930", "name": "시험", "execution_strength": value,
             "execution_strength_source": source}
    result = screener.screen_stocks([stock], bucket_mode=mode, include_v3_shadow=True)
    assert not result["main"] and not result["risk"]
    assert result["filtered_out"][0]["reason"] == "체결강도 미수신"
    direct = v3_engine.select_live_v3_candidates([stock])
    assert not direct["selected"] and direct["data_unavailable"]
    assert direct["execution_strength_unavailable_codes"] == ["005930"]


def prepare_enrichment(monkeypatch, quote):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 20, 19, 40)
    monkeypatch.setattr(screener, "datetime", Clock)
    monkeypatch.setattr(kw, "is_configured", lambda: True)
    monkeypatch.setattr(kw, "get_stock_info", lambda code: {"price": 191, "volume": 100000, "value": 19100000})
    monkeypatch.setattr(screener, "get_realtime_price", lambda code: {"price": 191})  # 토스 현재가 응답처럼 체결강도 없음
    monkeypatch.setattr(screener, "get_investor_trading_raw", lambda *a, **k: {})
    monkeypatch.setattr(screener, "_is_kiwoom_configured", lambda: False)
    monkeypatch.setattr(screener, "get_ohlcv", lambda *a, **k: history())
    monkeypatch.setattr(screener, "_get_trading_hours", lambda *a: {})
    calls = []
    def fetch(codes):
        calls.append(codes)
        return {"005930": quote}
    monkeypatch.setattr(kw, "get_market_snapshots", fetch)
    return calls


def test_toss_price_success_does_not_skip_actual_kiwoom_strength(monkeypatch):
    calls = prepare_enrichment(monkeypatch, {"date": "20261020", "time": "194000", "execution_strength": 121.17})
    item = screener.enrich_stock({"stock_code": "005930"})
    assert calls == [["005930"]]
    assert item["current_price"] == 191 and item["execution_strength"] == 121.17
    assert kw.has_trade_execution_strength(item)


@pytest.mark.parametrize("quote", [{}, {"date": "20261019", "execution_strength": 123}])
def test_unavailable_or_previous_day_strength_is_not_replaced_with_orderbook_or_candle(monkeypatch, quote):
    prepare_enrichment(monkeypatch, quote)
    item = screener.enrich_stock({"stock_code": "005930"})
    assert item["execution_strength"] is None
    assert item["execution_strength_source"] == "unavailable"


@pytest.mark.parametrize("strength", [0.0, 50.0, 121.17])
def test_precollected_strength_is_not_refetched_or_changed_to_candle_position(monkeypatch, strength):
    calls = prepare_enrichment(monkeypatch, {})
    item = screener.enrich_stock({"stock_code": "005930", "execution_strength": strength,
                                  "execution_strength_source": "trade_strength"})
    assert calls == [] and item["execution_strength"] == strength


def test_legacy_score_does_not_silently_change_zero_strength_to_fifty():
    zero = strategy_score.score_factors({"execution_strength": 0})
    fifty = strategy_score.score_factors({"execution_strength": 50})
    assert zero["flow"] < fifty["flow"]


def test_kiwoom_latest_trade_does_not_convert_missing_strength_to_zero(monkeypatch):
    monkeypatch.setattr(kw, "_call", lambda *a, **k: {"cntr_infr": [{"cur_prc": "191", "cntr_str": ""}]})
    assert kw.get_current_price("005930_AL")["strength"] is None


def test_empty_investor_response_is_recorded_without_fabricating_zero(monkeypatch):
    from telegram_bot import sender
    prepare_enrichment(monkeypatch, {"date": "20261020", "time": "194000", "execution_strength": 121.17})
    issues = []
    scope = sender.begin_recommendation_issues(issues)
    try:
        item = screener.enrich_stock({"stock_code": "005930"})
    finally:
        sender.end_recommendation_issues(scope)
    assert item["inv_foreign"] is None and item["inv_inst"] is None
    assert any(row["stage"] == "수급 자료" for row in issues)
