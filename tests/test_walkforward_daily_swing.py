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
