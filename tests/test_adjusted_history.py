"""기준일 보정·거래량 중복 보정 방지·차트 재사용을 실제 통신 없이 확인한다."""
import json
from datetime import date

import pandas as pd
import pytest

from stock import data, kiwoom_api as kw, krx_market as km, market_candidates as mc, screener

DAY = date(2026, 10, 28)
GET_OHLCV_DF = kw.get_ohlcv_df


def blocked(*args, **kwargs):
    pytest.fail("이 검사는 외부 API를 호출하면 안 됩니다")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(km, "_ADJUSTED_CACHE_PATH", tmp_path / "adjusted.json")
    monkeypatch.setattr(kw, "is_configured", lambda: True)
    monkeypatch.setattr(kw, "_call", blocked)
    monkeypatch.setattr(kw, "get_ohlcv_df", blocked)


def item(day="20261028", **changes):
    return dict(dt=day, open_pric="53000", high_pric="54000", low_pric="52000",
                cur_prc="53000", trde_qty="30310800", trde_prica="1611240", **changes)


def reply(rows, more="N", key=""):
    return {"return_code": 0, "stk_cd": "005930", "stk_dt_pole_chart_qry": rows,
            "cont-yn": more, "next-key": key}


def frame(day=DAY, count=90):
    prices = [100 + n for n in range(count)]
    result = pd.DataFrame({"Open": prices, "High": [v+2 for v in prices],
                           "Low": [v-2 for v in prices], "Close": prices,
                           "Volume": [100000]*count, "Value": [1000000000]*count},
                          index=pd.bdate_range(end=day, periods=count))
    result.attrs = {"source": "kiwoom_ka10081_AL", "market_scope": "KRX+NXT", "adjusted": True,
                    "adjustment_as_of": day.isoformat(), "volume_basis": "provider_adjusted"}
    return result


@pytest.mark.parametrize("adjusted", [True, False])
def test_chart_anchor_bounded_page_and_provider_volume(monkeypatch, adjusted):
    calls = []
    def fetch(api, path, body, **kwargs):
        calls.append(body)
        assert api == "ka10081"
        return reply([item(), item("20261027")], "Y", "unneeded-page")
    monkeypatch.setattr(kw, "_call", fetch)
    rows = kw.get_ohlcv("005930", 2, as_of=DAY, adjusted=adjusted)
    assert len(calls) == 1
    assert calls[0] == {"stk_cd": "005930", "base_dt": "20261028", "upd_stkpc_tp": "1" if adjusted else "0"}
    assert rows[0]["volume"] == 30310800  # 제공처 보정 거래량을 다시 50배 하지 않는다.
    assert rows[0]["close"] == 53000 and rows[0]["value"] == 1611240000000
    assert [row["date"] for row in rows] == ["20261027", "20261028"]


def test_page_boundary_duplicate_is_not_an_extra_bar(monkeypatch):
    pages = iter([reply([item(), item("20261027")], "Y", "p2"),
                  reply([item("20261027"), item("20261026")])])
    monkeypatch.setattr(kw, "_call", lambda *a, **k: next(pages))
    assert len(kw.get_ohlcv("005930", 3, as_of=DAY)) == 3


@pytest.mark.parametrize("bad", [
    reply([item("20261029")]), reply([item("bad")]), reply([None]),
    reply([item("20261027"), item()]), reply([dict(item(), trde_qty="-1")]),
    reply([dict(item(), high_pric="1")]), reply([dict(item(), cur_prc="NaN")]),
    dict(reply([item()]), stk_cd="000660"), dict(reply([item()]), stk_dt_pole_chart_qry={}),
    reply([item()], "Y", ""),
])
def test_invalid_official_response_is_rejected(monkeypatch, bad):
    monkeypatch.setattr(kw, "_call", lambda *a, **k: bad)
    with pytest.raises(km.MarketDataError):
        kw.get_ohlcv("005930", 3, as_of=DAY)


def test_failed_response_and_repeated_page_stop(monkeypatch):
    monkeypatch.setattr(kw, "_call", lambda *a, **k: {"return_code": 1})
    with pytest.raises(RuntimeError):
        kw.get_ohlcv("005930", 3, as_of=DAY)
    pages = iter([reply([item()], "Y", "p2"), reply([item()], "Y", "p3")])
    monkeypatch.setattr(kw, "_call", lambda *a, **k: next(pages))
    with pytest.raises(km.MarketDataError, match="진행"):
        kw.get_ohlcv("005930", 3, as_of=DAY)


def test_conflicting_duplicate_is_rejected(monkeypatch):
    pages = iter([reply([item()], "Y", "p2"), reply([dict(item(), trde_qty="1")])])
    monkeypatch.setattr(kw, "_call", lambda *a, **k: next(pages))
    with pytest.raises(km.MarketDataError, match="중복"):
        kw.get_ohlcv("005930", 3, as_of=DAY)


def test_dataframe_marks_price_and_volume_basis(monkeypatch):
    monkeypatch.setattr(kw, "_call", lambda *a, **k: reply([item()]))
    result = GET_OHLCV_DF("005930", 1, as_of=DAY)
    assert result.iloc[-1]["Volume"] == 30310800
    assert result.iloc[-1]["Value"] == 1611240000000
    assert result.attrs == {"source": "kiwoom_ka10081_KRX", "adjusted": True,
                            "market_scope": "KRX",
                            "adjustment_as_of": DAY.isoformat(), "volume_basis": "provider_adjusted"}


def test_as_of_never_slices_today_adjusted_data(monkeypatch):
    calls = []
    monkeypatch.setattr(data, "get_ohlcv", blocked)
    def fetch(code, days, **kwargs):
        calls.append((code, days, kwargs))
        return frame()
    monkeypatch.setattr(kw, "get_ohlcv_df", fetch)
    data.get_ohlcv_as_of("005930", DAY, lookback=90)
    assert calls == [("005930_AL", 90, {"as_of": DAY, "adjusted": True})]
    monkeypatch.setattr(kw, "is_configured", lambda: False)
    with pytest.raises(RuntimeError):
        data.get_ohlcv_as_of("005930", DAY)


def test_same_anchor_cache_reuses_and_keeps_provider_values(monkeypatch):
    calls = []
    def fetch(code, days, **kwargs):
        calls.append((code, days, kwargs))
        return frame()
    monkeypatch.setattr(kw, "get_ohlcv_df", fetch)
    first, meta = km.get_adjusted_history(DAY, ["005930"])
    second, again = km.get_adjusted_history(DAY, ["005930"])
    assert len(first["005930"]) == 89 and first["005930"].index.max().date() < DAY
    assert first["005930"].iloc[-1]["Volume"] == 100000
    pd.testing.assert_frame_equal(first["005930"], second["005930"], check_freq=False)
    assert len(calls) == 1 and meta["downloaded_stocks"] == 1 and again["cached_stocks"] == 1
    assert calls[0][1:] == (91, {"as_of": DAY, "adjusted": True})


def test_anchor_changes_replace_cache_but_old_research_preserves_newer_cache(monkeypatch):
    calls = []
    def fetch(code, days, *, as_of, **kwargs):
        calls.append(as_of)
        return frame(as_of)
    monkeypatch.setattr(kw, "get_ohlcv_df", fetch)
    km.get_adjusted_history(DAY, ["005930"])
    saved = km._ADJUSTED_CACHE_PATH.read_bytes()
    km.get_adjusted_history(date(2018, 4, 27), ["005930"])
    assert km._ADJUSTED_CACHE_PATH.read_bytes() == saved
    km.get_adjusted_history(date(2026, 10, 29), ["000660"])
    payload = json.loads(km._ADJUSTED_CACHE_PATH.read_text())
    assert payload["as_of"] == "2026-10-29" and set(payload["stocks"]) == {"000660"}
    assert len(calls) == 3


def test_larger_bar_request_refreshes_short_cache_once(monkeypatch):
    calls = []
    def fetch(code, days, **kwargs):
        calls.append(days)
        return frame(count=min(8, days))
    monkeypatch.setattr(kw, "get_ohlcv_df", fetch)
    km.get_adjusted_history(DAY, ["005930"], bars=2)
    km.get_adjusted_history(DAY, ["005930"], bars=90)
    km.get_adjusted_history(DAY, ["005930"], bars=90)
    assert calls == [3, 91]  # 실제 상장 이력이 짧으면 매번 재조회하지 않는다.


def test_current_day_inclusion_is_a_different_cache_view(monkeypatch):
    calls = []
    monkeypatch.setattr(kw, "get_ohlcv_df", lambda *a, **k: (calls.append(k) or frame()))
    km.get_adjusted_history(DAY, ["005930"], include_as_of=False)
    frames, _ = km.get_adjusted_history(DAY, ["005930"], include_as_of=True)
    assert frames["005930"].index[-1].date() == DAY and len(calls) == 2


def test_provider_failure_preserves_existing_cache_without_fallback(monkeypatch):
    monkeypatch.setattr(kw, "get_ohlcv_df", lambda *a, **k: frame())
    km.get_adjusted_history(DAY, ["005930"])
    saved = km._ADJUSTED_CACHE_PATH.read_bytes()
    def fail(*a, **k):
        raise RuntimeError("test-only")
    monkeypatch.setattr(kw, "get_ohlcv_df", fail)
    with pytest.raises(km.MarketDataError, match="연결 실패"):
        km.get_adjusted_history(date(2026,10,29), ["005930"])
    assert km._ADJUSTED_CACHE_PATH.read_bytes() == saved


def test_large_download_resumes_from_completed_checkpoint(monkeypatch):
    codes = [f"{n:06}" for n in range(101)]
    calls = []
    def fetch(code, **kwargs):
        calls.append(code)
        if code == "000100_AL":
            raise RuntimeError("test-only")
        return frame()
    monkeypatch.setattr(kw, "get_ohlcv_df", fetch)
    with pytest.raises(km.MarketDataError):
        km.get_adjusted_history(DAY, codes)
    assert len(json.loads(km._ADJUSTED_CACHE_PATH.read_text())["stocks"]) == 100
    calls.clear()
    monkeypatch.setattr(kw, "get_ohlcv_df", lambda code, **k: (calls.append(code) or frame()))
    _, meta = km.get_adjusted_history(DAY, codes)
    assert calls == ["000100_AL"] and meta["cached_stocks"] == 100


def test_wrong_adjustment_anchor_is_not_accepted(monkeypatch):
    stale = frame(date(2026,10,27))
    monkeypatch.setattr(kw, "get_ohlcv_df", lambda *a, **k: stale)
    frames, meta = km.get_adjusted_history(DAY, ["005930"])
    assert not frames and meta["missing"]["005930"] == "adjusted_history_invalid"


@pytest.mark.parametrize("content", ["{broken", json.dumps({"version": 1, "as_of": "2026-10-28", "include_as_of": False, "stocks": {"005930": 42}})])
def test_corrupt_cache_is_preserved(content):
    km._ADJUSTED_CACHE_PATH.write_text(content, encoding="utf-8")
    with pytest.raises(km.MarketDataError, match="캐시"):
        km.get_adjusted_history(DAY, ["005930"])
    assert km._ADJUSTED_CACHE_PATH.read_text(encoding="utf-8") == content


def test_missing_or_unverified_adjusted_data_is_not_used(monkeypatch):
    unverified = frame()
    unverified.attrs = {}
    monkeypatch.setattr(kw, "get_ohlcv_df", lambda code, **k: pd.DataFrame() if code == "005930_AL" else unverified)
    frames, meta = km.get_adjusted_history(DAY, ["005930", "000660"])
    assert not frames
    assert meta["missing"] == {"005930": "adjusted_history_missing", "000660": "adjusted_history_invalid"}


@pytest.mark.parametrize("last_close", [189, 190])
def test_live_selection_reuses_frozen_adjusted_chart_without_refetch(monkeypatch, last_close):
    history = frame(count=90)
    history.loc[history.index[-1], "Close"] = last_close
    stock, reason = mc._candidate("005930", {"name": "시험"}, history, DAY, None)
    assert not reason
    stock.update(execution_strength=123, execution_strength_source="trade_strength",
                 candidate_price_timestamp="2026-10-28T15:00:00+09:00")
    for name in ("get_ohlcv", "get_realtime_price", "_get_naver_integration", "get_investor_trading_raw", "analyze_overnight_setup"):
        monkeypatch.setattr(screener, name, blocked)
    monkeypatch.setattr(kw, "get_stock_info", lambda code: {"price": 999, "volume": 999999,
                                                          "value": 99999999, "shares": 1000, "per": 12})
    monkeypatch.setattr(screener, "_is_kiwoom_configured", lambda: False)
    monkeypatch.setattr(screener, "_get_trading_hours", lambda *a: "KRX")
    result = screener.enrich_stock(stock, investor_cache={"005930": {"foreign": 1, "inst": 2, "indiv": -3}})
    assert result["current_price"] == last_close and result["volume"] == 100000
    assert result["per"] == "12" and result["market_cap_raw"] == last_close * 1000
    assert result["indicator_bar_count"] == 90 and result["snapshot_ts"] == stock["candidate_price_timestamp"]
    assert result["overnight_score"] == stock["candidate_pre_score"]
    assert "_analysis_history" not in result and "_candidate_technical" not in result
    from stock.v3_engine import live_candidate_to_v3_row
    from stock.v3_shadow_tracker import _compact_pick

    row = live_candidate_to_v3_row(result)
    compact = _compact_pick(row)
    assert row["return_5d_pct"] == round((last_close / 184 - 1) * 100, 4)
    assert row["return_20d_pct"] == round((last_close / 169 - 1) * 100, 4)
    assert row["close_position_pct"] == (last_close - 187) / 4 * 100
    assert row["ma5_above_ma20"] is True
    for key in ("return_5d_pct", "return_20d_pct", "close_position_pct"):
        assert compact[key] == row[key]
    historical = live_candidate_to_v3_row(screener.enrich_stock(stock, as_of=DAY))
    for key in ("return_5d_pct", "return_20d_pct", "close_position_pct", "ma5_above_ma20"):
        assert historical[key] == row[key]
    json.dumps(result, ensure_ascii=False)


def test_official_basis_does_not_require_reference_price_exact_equality():
    history = frame(date(2026,10,27))
    history.attrs["adjustment_as_of"] = DAY.isoformat()
    snapshot = {"date": "20261028", "time": "150000", "Open": 190, "High": 192,
                "Low": 188, "Close": 190, "Volume": 100000, "Value": 19000000,
                "base_price": 188, "execution_strength": 123, "source": "ka10095_AL", "market_scope": "KRX+NXT"}
    selected, reason = mc._candidate("005930", {}, history, DAY, snapshot)
    assert selected and not reason
    history.attrs = {}
    selected, reason = mc._candidate("005930", {}, history, DAY, snapshot)
    assert selected is None and reason == "history_price_basis_mismatch"
