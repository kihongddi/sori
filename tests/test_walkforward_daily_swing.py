"""walkforward_daily_swing 집계 스모크."""

from datetime import date

import pandas as pd
from types import SimpleNamespace

from stock import backtest as bt
from stock import walkforward_daily_swing as wf


def test_eval_t1_prices_for_rec_ohlcv_as_of_finds_historical_bar(monkeypatch):
    """워크포워드: '오늘'이 아닌 과거 T+1 봉을 쓰려면 ohlcv_as_of로 일봉을 잘라야 한다."""
    eval_d = date(2026, 1, 5)
    idx = pd.DatetimeIndex([pd.Timestamp("2026-01-02"), pd.Timestamp("2026-01-05")])
    hist = pd.DataFrame(
        {
            "Open": [100.0, 105.0],
            "High": [102.0, 110.0],
            "Low": [99.0, 104.0],
            "Close": [101.0, 108.0],
            "Volume": [1.0, 2.0],
        },
        index=idx,
    )

    def fake_as_of(code, as_of, lookback=120):
        assert code == "005930"
        assert as_of == eval_d
        return hist

    monkeypatch.setattr("stock.data.get_ohlcv_as_of", fake_as_of)
    rec = SimpleNamespace(stock_code="005930", stock_name="TEST", entry_price=100.0)
    out = bt._eval_t1_prices_for_rec(rec, eval_d, "2026-01-02", ohlcv_as_of=eval_d)
    assert out is not None
    assert out["outcome"] in ("승", "패", "청산")
    m = out.get("mnote") or ""
    assert "T+1" in m
    assert ("일봉" in m) or ("09:00" in m) or ("분봉" in m)


def test_run_daily_swing_walkforward_aggregates(monkeypatch):
    def fake_iter(since, until):
        yield date(2026, 2, 2)

    def fake_simulate(d, *, json_store, universe, mode):
        return (
            [
                {"outcome": "승", "return_pct": 1.0, "rec_date": d.isoformat(), "stock_code": "000001"},
                {"outcome": "패", "return_pct": -0.5, "rec_date": d.isoformat(), "stock_code": "000002"},
                {"outcome": "스킵", "note": "x", "rec_date": d.isoformat(), "stock_code": "000003"},
            ],
            "json",
            {"rec_date": d.isoformat(), "json_block": None, "screen_meta": None},
        )

    monkeypatch.setattr(wf, "iter_krx_market_days", fake_iter)
    monkeypatch.setattr(wf, "simulate_trading_day", fake_simulate)
    monkeypatch.setattr(wf, "load_daily_recommendations", lambda: {})
    monkeypatch.setattr(wf, "krx_marcap_universe", lambda n=200: ("005930",))

    r = wf.run_daily_swing_walkforward(date(2026, 2, 2), date(2026, 2, 2), mode="merged")
    assert r["trading_days"] == 1
    assert r["judged_total"] == 2
    assert r["wins"] == 1
    assert r["losses"] == 1
    assert r["skips"] == 1


def test_render_walkforward_brief_report_smoke():
    from stock.walkforward_daily_swing import render_walkforward_brief_report

    txt = render_walkforward_brief_report(
        {
            "since": "2026-01-01",
            "until": "2026-01-31",
            "mode": "merged",
            "wins": 1,
            "losses": 1,
            "liquidations": 0,
            "judged_total": 2,
            "skips": 0,
            "win_rate_pct": 50.0,
            "trading_days": 1,
            "report": {"walkforward_ohlcv": "pykrx_preferred"},
            "rows": [
                {
                    "outcome": "승",
                    "detail": {"t1_eval": {"mnote": "T+1 09:00~10:00 1분봉 기준"}},
                },
                {
                    "outcome": "패",
                    "detail": {"t1_eval": {"mnote": "T+1 일봉 fallback"}},
                },
            ],
            "per_day": [{"date": "2026-01-02", "source": "screen", "n_picks": 2}],
        }
    )
    assert "승 **1**" in txt
    assert "패 **1**" in txt
    assert "분봉" in txt or "09:00" in txt


def test_write_markdown_report_starts_with_utf8_bom(tmp_path):
    from stock.walkforward_daily_swing import write_markdown_report

    p = tmp_path / "wf.md"
    write_markdown_report(
        {
            "since": "2026-01-01",
            "until": "2026-01-02",
            "mode": "merged",
            "universe_size": 10,
            "trading_days": 1,
            "picks_total": 0,
            "judged_total": 0,
            "wins": 0,
            "losses": 0,
            "liquidations": 0,
            "skips": 0,
            "win_rate_pct": 0.0,
            "report": {"note": "테스트"},
            "per_day": [],
            "rows": [],
        },
        p,
    )
    assert p.read_bytes().startswith(b"\xef\xbb\xbf")


def test_render_walkforward_markdown_smoke():
    from stock.walkforward_daily_swing import render_walkforward_markdown

    md = render_walkforward_markdown(
        {
            "since": "2026-01-01",
            "until": "2026-01-02",
            "mode": "merged",
            "universe_size": 10,
            "trading_days": 1,
            "picks_total": 1,
            "judged_total": 1,
            "wins": 1,
            "losses": 0,
            "liquidations": 0,
            "skips": 0,
            "win_rate_pct": 100.0,
            "report": {"note": "test"},
            "per_day": [{"date": "2026-01-02", "source": "json", "n_picks": 1, "meta": {}}],
            "rows": [
                {
                    "rec_date": "2026-01-02",
                    "stock_code": "005930",
                    "stock_name": "삼성전자",
                    "bucket": "main",
                    "source": "json",
                    "outcome": "승",
                    "return_pct": 1.2,
                    "hit_stop": 0,
                    "detail": {
                        "eval_date": "2026-01-03",
                        "pick_snapshot": {"stock_code": "005930", "screen_score": 88.1},
                        "entry_trace": {"final_entry_price": 70000},
                        "t1_eval": {"t1_return": 1.2, "hit_stop": 0},
                    },
                }
            ],
        }
    )
    assert "005930" in md
    assert "상세 보고서" in md
