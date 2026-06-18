from stock.overnight_engine_compare import (
    render_overnight_engine_compare_markdown,
    select_legacy_engine,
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
                "delta_avg_return_pct": 1.2,
                "delta_win_rate_pct": 3.4,
            },
            "by_market": {"legacy": {}, "new": {}},
            "by_bucket": {"legacy": {}, "new": {}},
            "data_rules": {"x": "y"},
        }
    )

    assert "SORI 종가베팅 엔진 비교 보고서" in md
    assert "종가베팅 기대값 엔진" in md
