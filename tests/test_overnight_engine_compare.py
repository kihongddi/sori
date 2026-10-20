from datetime import date

import research.overnight_engine_compare as compare

from research.overnight_engine_compare import (
    mixed_grid_param_sets,
    render_overnight_engine_compare_markdown,
    select_legacy_engine,
    select_mixed_engine,
    select_new_engine,
)


def _row(code, *, legacy, edge, gain=5.0, overnight=70.0, verdict="종가 진입 적합", theme="A"):
    return {
        "stock_code": code,
        "name": code,
        "theme": theme,
        "legacy_screen_score": legacy,
        "overnight_edge_score": edge,
        "stock_diff": gain,
        "above_ma5": True,
        "overnight_score": overnight,
        "overnight_verdict": verdict,
        "trading_value": 10_000_000_000,
        "volume_ratio20": 2.0,
        "inv_foreign": 1,
        "inv_inst": 1,
        "risk_warnings": [],
    }


def test_new_engine_filters_low_edge_score_but_legacy_keeps_it():
    rows = [
        _row("000001", legacy=80, edge=30, theme="A"),
        _row("000002", legacy=55, edge=68, theme="B"),
        _row("000003", legacy=54, edge=60, theme="C"),
        _row("000004", legacy=53, edge=51, theme="D"),
    ]

    legacy = select_legacy_engine(rows)
    new = select_new_engine(rows)

    assert "000001" in {x["stock_code"] for x in legacy}
    assert "000001" not in {x["stock_code"] for x in new}
    assert all(x["overnight_edge_score"] >= 52 for x in new)


def test_mixed_engine_blends_legacy_tail_with_edge_filter():
    rows = [
        _row("000001", legacy=82, edge=49, theme="A"),
        _row("000002", legacy=55, edge=68, theme="B"),
        _row("000003", legacy=54, edge=60, theme="C"),
        _row("000004", legacy=40, edge=45, theme="D"),
    ]

    new = select_new_engine(rows)
    mixed = select_mixed_engine(rows)

    assert "000001" not in {x["stock_code"] for x in new}
    assert "000001" in {x["stock_code"] for x in mixed}
    first = next(x for x in mixed if x["stock_code"] == "000001")
    assert first["mixed_raw_score"] > first["overnight_edge_score"]
    assert first["selection_score_type"] == "mixed_score"


def test_mixed_engine_uses_looser_nxt_day_gain_profile():
    krx = _row("000010", legacy=72, edge=66, gain=17.0, theme="A")
    krx["trading_hours"] = {"nxt": False}
    nxt = _row("000011", legacy=72, edge=66, gain=17.0, theme="B")
    nxt["trading_hours"] = {"nxt": True}

    selected = select_mixed_engine([krx, nxt])
    by_code = {x["stock_code"]: x for x in selected}

    assert by_code["000011"]["engine_bucket"] == "main"
    assert by_code["000010"]["engine_bucket"] == "risk"


def test_mixed_engine_fills_diversification_slots_when_strict_pool_is_thin():
    rows = [
        _row("000020", legacy=72, edge=66, theme="A"),
        _row("000021", legacy=46, edge=45, theme="B"),
        _row("000022", legacy=45, edge=44, theme="C"),
        _row("000023", legacy=34, edge=24, theme="D"),
    ]

    selected = select_mixed_engine(rows)
    by_code = {x["stock_code"]: x for x in selected}

    assert len(selected) == 3
    assert by_code["000021"]["engine_reason"] == "mixed_diversification_fill"
    assert by_code["000022"]["engine_reason"] == "mixed_diversification_fill"
    assert "000023" not in by_code


def test_evaluate_pick_reuses_performance_cache(monkeypatch):
    compare._ENTRY_PROXY_CACHE.clear()
    compare._WINDOW_CACHE.clear()
    compare._PICK_PERFORMANCE_CACHE.clear()

    calls = {"strict": 0}

    def fake_strict_window(code, eval_date):
        calls["strict"] += 1
        return {
            "start_price": 101.0,
            "window_high": 105.0,
            "window_low": 99.0,
            "window_close": 103.0,
            "sell_window_high": 105.0,
            "window_volume": 1000,
            "sell_high_hh": 9,
            "sell_high_mm": 1,
            "source_note": "test_window",
            "eval_window": "09:00~09:10",
        }

    monkeypatch.setattr(compare, "_market_tag_for_row", lambda row, rec_date: "[KRX]")
    monkeypatch.setattr(compare, "_strict_window_fallback_for_krx", fake_strict_window)

    row = _row("000040", legacy=72, edge=66)
    row["current_price"] = 100.0
    first = compare.evaluate_pick(row, date(2026, 6, 16))
    compare._WINDOW_CACHE.clear()
    second = compare.evaluate_pick({**row, "engine": "mixed_grid:test"}, date(2026, 6, 16))

    assert calls["strict"] == 1
    assert first["status"] == "evaluated"
    assert second["return_pct"] == 4.7585


def test_mixed_grid_param_sets_have_weight_and_threshold_variants():
    grid = mixed_grid_param_sets()

    assert len(grid) >= 6
    assert any(x["legacy_weight"] == 0.45 and x["edge_weight"] == 0.55 for x in grid)
    assert any(x["nxt"]["day_gain_penalty_per_pct"] < x["krx"]["day_gain_penalty_per_pct"] for x in grid)


def test_render_overnight_engine_compare_markdown_smoke():
    md = render_overnight_engine_compare_markdown(
        {
            "since": "2025-01-01",
            "requested_until": "2026-06-18",
            "until": "2026-06-17",
            "generated_at": "2026-06-18T00:00:00",
            "settings": {"universe_size": 200, "max_scan": 140, "max_candidates": 45},
            "summary": {
                "legacy": {"pick_count": 1, "evaluated_count": 1, "win_count": 1, "loss_count": 0},
                "new": {"pick_count": 1, "evaluated_count": 1, "win_count": 0, "loss_count": 1},
                "mixed": {"pick_count": 1, "evaluated_count": 1, "win_count": 1, "loss_count": 0},
                "delta_new_vs_legacy_avg_return_pct": 1.2,
                "delta_new_vs_legacy_win_rate_pct": 3.4,
                "delta_mixed_vs_legacy_avg_return_pct": 0.5,
                "delta_mixed_vs_new_avg_return_pct": 0.2,
                "delta_mixed_vs_legacy_open_return_pct": 0.1,
            },
            "by_market": {"legacy": {}, "new": {}, "mixed": {}},
            "by_bucket": {"legacy": {}, "new": {}, "mixed": {}},
            "grid_search": [
                {
                    "grid_id": "lw45_ew55_thr+0_base",
                    "objective": 123.4,
                    "tail_retention_pct": 90.0,
                    "defense_ok": True,
                    "stats": {
                        "avg_return_pct": 1.0,
                        "avg_open_return_pct": 0.5,
                        "hit_3pct_rate_pct": 40.0,
                        "touch_minus_5pct_rate_pct": 8.0,
                    },
                }
            ],
            "data_rules": {"x": "y"},
        }
    )

    assert "SORI 종가베팅 엔진 비교 보고서" in md
    assert "현재 새 엔진" in md
    assert "혼합형 엔진" in md
    assert "혼합형 그리드 탐색 Top 5" in md
    assert "0~1종목일" in md
