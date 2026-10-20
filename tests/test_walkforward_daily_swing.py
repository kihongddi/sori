"""walkforward_daily_swing 집계 스모크."""

from datetime import date

import pandas as pd
from types import SimpleNamespace

from stock import backtest as bt
from research import walkforward_daily_swing as wf


def _ohlcv_frame(as_of: date, closes: list[float], volumes: list[float] | None = None) -> pd.DataFrame:
    volumes = volumes or [100_000_000.0] * len(closes)
    idx = pd.date_range(end=pd.Timestamp(as_of), periods=len(closes), freq="B")
    return pd.DataFrame(
        {
            "Open": [c * 0.99 for c in closes],
            "High": [c * 1.02 for c in closes],
            "Low": [c * 0.98 for c in closes],
            "Close": closes,
            "Volume": volumes,
        },
        index=idx,
    )


def test_broad_candidate_builder_includes_non_theme_sources(monkeypatch):
    as_of = date(2026, 2, 2)
    frames = {
        "000001": _ohlcv_frame(
            as_of,
            [90, 91, 92, 93, 94, 95, 96, 98, 100, 101, 102, 103, 104, 110],
            [100_000_000.0] * 13 + [700_000_000.0],
        ),
        "000002": _ohlcv_frame(
            as_of,
            [90, 92, 94, 96, 98, 100, 103, 106, 109, 112, 110, 108, 106, 105],
            [300_000_000.0] * 14,
        ),
        "000003": _ohlcv_frame(
            as_of,
            [99, 100, 101, 100, 101, 100, 101, 100, 101, 100, 100.5, 101, 100.8, 101],
            [2_000_000_000.0] * 14,
        ),
    }

    def fake_as_of(code, d, lookback=80):
        assert d == as_of
        return frames.get(code, pd.DataFrame())

    monkeypatch.setattr("stock.market_candidates.get_ohlcv_as_of", fake_as_of)

    candidates, diag = wf.build_momentum_candidates_for_date(
        as_of,
        ("000001", "000002", "000003"),
        max_scan=3,
        max_candidates=10,
        diagnostics=True,
    )

    by_code = {row["stock_code"]: row for row in candidates}
    assert "leader" in by_code["000001"]["candidate_sources"]
    assert "pullback" in by_code["000002"]["candidate_sources"]
    assert "large_value" in by_code["000003"]["candidate_sources"]
    assert diag["source_counts"]["leader"] >= 1
    assert diag["source_counts"]["pullback"] >= 1
    assert diag["source_counts"]["large_value"] >= 1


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
    assert out["outcome"] in ("승", "패")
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
    from research.walkforward_daily_swing import render_walkforward_brief_report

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
    from research.walkforward_daily_swing import write_markdown_report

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
    from research.walkforward_daily_swing import render_walkforward_markdown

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


def test_run_backtest_comparison_adds_close_trade_metrics(monkeypatch):
    def fake_run(*args, **kwargs):
        return {
            "since": "2026-01-02",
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
            "report": {},
            "rows": [
                {
                    "rec_date": "2026-01-02",
                    "stock_code": "005930",
                    "stock_name": "삼성전자",
                    "bucket": "main",
                    "source": "json",
                    "outcome": "승",
                    "return_pct": 2.0,
                    "hit_stop": 0,
                    "detail": {
                        "eval_date": "2026-01-05",
                        "pick_snapshot": {"stock_diff": 4.0},
                        "t1_eval": {"t1_high": 108.0, "t1_low": 99.0},
                    },
                }
            ],
        }

    def fake_bar(code, d):
        if d == date(2026, 1, 2):
            return {"open": 98.0, "high": 103.0, "low": 97.0, "close": 100.0, "volume": 1}
        return {"open": 104.0, "high": 109.0, "low": 99.0, "close": 105.0, "volume": 1}

    monkeypatch.setattr(wf, "run_daily_swing_walkforward", fake_run)
    monkeypatch.setattr(wf, "_daily_bar_for_date", fake_bar)

    out = wf.run_backtest_comparison(date(2026, 1, 2), date(2026, 1, 2), universe_size=10)

    assert out["existing_t1"]["trade_count"] == 1
    assert out["close_to_next_open"]["trade_count"] == 1
    assert out["close_to_next_open"]["avg_return_pct"] == 3.7608
    assert out["close_to_next_open"]["hit_3pct_rate_pct"] == 100.0


def test_render_backtest_compare_markdown_smoke():
    md = wf.render_backtest_compare_markdown(
        {
            "since": "2026-01-01",
            "until": "2026-01-31",
            "mode": "merged",
            "universe_size": 10,
            "generated_at": "2026-02-01T00:00:00",
            "existing_t1": {
                "trade_count": 2,
                "win_rate_pct": 50.0,
                "avg_return_pct": 1.0,
                "cumulative_simple_return_pct": 2.0,
            },
            "close_to_next_open": {
                "trade_count": 2,
                "win_rate_pct": 50.0,
                "avg_return_pct": 0.5,
                "cumulative_simple_return_pct": 1.0,
                "max_possible_avg_pct": 3.0,
                "worst_window_avg_pct": -2.0,
                "hit_3pct_rate_pct": 50.0,
                "hit_5pct_rate_pct": 0.0,
                "touch_minus_5pct_rate_pct": 0.0,
            },
            "notes": ["테스트"],
        }
    )

    assert "종가매수" in md
    assert "+3% 도달률" in md
