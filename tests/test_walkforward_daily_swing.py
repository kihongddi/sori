"""walkforward_daily_swing 집계 스모크."""

from datetime import date

from stock import walkforward_daily_swing as wf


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
