"""실제 API·DM 없이 당일 수급과 확정된 설명 자료를 검사한다."""
import asyncio
import json
from copy import deepcopy
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stock import analyzer, data, indicators, kiwoom_api, toss_api, v3_engine
from telegram_bot import sender
from utils import ai_client


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(data, "_investor_cache", {})
    monkeypatch.setattr(sender, "send_error_alert", lambda *args: False)
    def unexpected(*args, **kwargs):
        raise AssertionError("시험에서 실제 외부 조회 금지")
    monkeypatch.setattr(toss_api, "_request", unexpected)
    monkeypatch.setattr(kiwoom_api, "_call", unexpected)


def test_toss_daily_flow_keeps_missing_individual_distinct_from_zero(monkeypatch):
    day = date(2026, 10, 16)
    def request(method, path, **kwargs):
        assert method == "GET" and path.endswith("/005930/investor-trading")
        assert kwargs["params"] == {"count": 1, "until": day.isoformat()}
        return {"records": [{"date": day.isoformat(), "foreigner": {"netBuyVolume": 0},
                             "institution": {"netBuyVolume": -20}, "individual": None}]}
    monkeypatch.setattr(toss_api, "_request", request)
    result = toss_api.get_daily_investor_trading("005930", day)
    assert result["foreign"] == 0 and result["inst"] == -20
    assert result["indiv"] is None and result["status"] == "provisional"
    assert result["unit"] == "주" and result["period_days"] == 1
    monkeypatch.setattr(toss_api, "_request", lambda *a, **k: {"records": [{"date": "2026-10-15"}]})
    assert toss_api.get_daily_investor_trading("005930", day) == {}


def test_kiwoom_daily_flow_uses_exact_date_combined_market_and_shares(monkeypatch):
    day = date(2026, 10, 16)
    def call(api, endpoint, params):
        assert api == "ka10059" and endpoint == "/api/dostk/stkinfo"
        assert params == {"dt": "20261016", "stk_cd": "005930_AL", "amt_qty_tp": "2", "trde_tp": "0", "unit_tp": "1"}
        return {"stk_invsr_orgn": [{"dt": "20261015", "ind_invsr": "999"},
                                   {"dt": "20261016", "frgnr_invsr": "+1,000", "orgn": "-900", "ind_invsr": "-90"}]}
    monkeypatch.setattr(kiwoom_api, "_call", call)
    result = kiwoom_api.get_daily_investor_trading("005930_AL", day)
    assert (result["foreign"], result["inst"], result["indiv"]) == (1000, -900, -90)
    assert result["market_scope"] == "KRX+NXT" and result["updated_at"] is None


@pytest.mark.parametrize("primary", ["valid", "wrong_date", "wrong_unit", "empty", "error"])
def test_daily_provider_uses_one_valid_source_and_reuses_cache(monkeypatch, primary):
    today = datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()
    base = {"date": today, "unit": "주", "period_days": 1, "market_scope": "KRX+NXT", "foreign": 0, "inst": 0, "indiv": None}
    calls = []
    def toss(code, day):
        calls.append("toss")
        if primary == "error":
            raise TimeoutError()
        if primary == "empty":
            return {}
        return {**base, **({"date": "2000-01-01"} if primary == "wrong_date" else
                          {"unit": "원"} if primary == "wrong_unit" else {})}
    def kiwoom(code, day):
        calls.append("kiwoom")
        return {**base, "indiv": 123}
    monkeypatch.setattr(toss_api, "is_configured", lambda: True)
    monkeypatch.setattr(data, "_KIWOOM", True)
    monkeypatch.setattr(toss_api, "get_daily_investor_trading", toss)
    monkeypatch.setattr(kiwoom_api, "get_daily_investor_trading", kiwoom)
    result = data.get_investor_trading_raw("005930", days=1)
    assert result["date"] == today and result["unit"] == "주"
    assert calls == (["toss"] if primary == "valid" else ["toss", "kiwoom"])
    assert data.get_investor_trading_raw("005930", days=1) == result
    assert len(calls) == (1 if primary == "valid" else 2)


def test_flat_prices_are_serializable_and_use_sma20_50():
    frame = pd.DataFrame({"Open": [100.0]*90, "High": [100.0]*90, "Low": [100.0]*90,
                          "Close": [100.0]*90, "Volume": [100]*90})
    snapshot = indicators.get_all_indicators(frame)
    json.dumps(snapshot, allow_nan=False)
    assert snapshot["rsi"] == 50 and snapshot["ma"][50] == 100
    assert 60 not in snapshot["ma"]
    row = v3_engine.live_candidate_to_v3_row({"stock_code": "005930", "current_price": 100,
                                             "ma20": 99, "ma50": 98})
    assert row["ma20_above_ma50"] is True


def test_unknown_flow_does_not_claim_neutral_or_actual_zero():
    result = indicators.calc_investor_signal({"외국인": None, "기관": None, "개인": None})
    assert result["label"] == "수급 미확인"
    assert "개인 미확인" in result["details"]
    assert result["signal"] == 0


def test_explanation_does_not_refetch_or_rewrite_selection(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("설명 단계에서 조회·재계산했습니다")
    for name in ("get_ohlcv", "get_fundamental", "get_investor_trading", "get_realtime_price",
                 "get_all_indicators", "analyze_overnight_setup", "analyze_entry_discipline"):
        monkeypatch.setattr(analyzer, name, forbidden)
    monkeypatch.setattr(analyzer, "_get_learning_context", lambda: "")
    monkeypatch.setattr(ai_client, "call_ai_with_status", lambda *a, **k: ai_client.AIResult("선정 근거: 저장한 수치입니다."))
    stock = {"stock_code": "005930", "name": "시험", "current_price": 10000,
             "analysis_indicators": {"ma": {"20": 9000, "50": 8500}, "volume": {"today": 100}},
             "inv_foreign": 0, "inv_inst": -10, "inv_indiv": None, "screen_score": 70}
    before = deepcopy(stock)
    prompt = analyzer.build_swing_prompt(stock, stock["analysis_indicators"], {}, {})
    assert "MA50=8500" in prompt
    assert "개인: 미확인" in prompt
    result = asyncio.run(analyzer.analyze_swing(stock))
    assert "저장한 수치" in result and stock == before
