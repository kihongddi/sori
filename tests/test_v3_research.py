from research.v3_research import V3AuditConfig, audit_v3_dataset, render_v3_audit_markdown


def _row(day, code, open_return, *, window_return=None, stock_diff=3.0):
    return {
        "rec_date": day,
        "stock_code": code,
        "open_return_pct": open_return,
        "return_pct": open_return if window_return is None else window_return,
        "stock_diff": stock_diff,
        "volume_ratio20": 1.0,
    }


def test_audit_excludes_price_gap_and_duplicate_rows():
    payload = {
        "candidate_rows": [
            _row("2026-01-02", "1", 1.0),
            _row("2026-01-02", "1", 1.0),
            _row("2026-01-03", "2", 350.0),
        ],
        "dataset_summary": {"trading_days": 3},
    }

    audit = audit_v3_dataset(payload)

    assert audit["data_quality"]["duplicate_rows"] == 1
    assert audit["data_quality"]["anomaly_rows_excluded"] == 1
    assert audit["data_quality"]["anomaly_codes"] == {"000002": 1}
    assert audit["data_quality"]["clean_rows"] == 1


def test_primary_metric_uses_first_price_not_optimistic_window_mark():
    payload = {
        "candidate_rows": [
            _row("2026-01-02", "1", -1.0, window_return=4.0, stock_diff=1.0),
            _row("2026-01-03", "2", 1.0, window_return=6.0, stock_diff=-1.0),
            _row("2026-01-04", "3", 0.0, window_return=5.0, stock_diff=0.0),
        ]
    }

    audit = audit_v3_dataset(payload)

    assert audit["return_distortion"]["primary_clean"]["avg_pct"] == -0.23
    assert audit["return_distortion"]["optimistic_window_clean"]["avg_pct"] == 4.7585
    assert audit["return_distortion"]["avg_optimistic_minus_primary_pct"] == 4.9885


def test_friction_is_applied_before_daily_equal_weight_metrics():
    payload = {
        "candidate_rows": [
            _row("2026-01-02", "1", 1.0, stock_diff=-1.0),
            _row("2026-01-02", "2", -1.0, stock_diff=0.0),
            _row("2026-01-03", "3", 1.0, stock_diff=1.0),
        ]
    }

    audit = audit_v3_dataset(payload)
    scenario = audit["friction_scenarios"]["friction_0.30pct"]

    assert scenario["row_level"]["avg_pct"] == -0.1974
    assert scenario["daily_equal_weight"]["avg_pct"] == -0.0311
    assert scenario["daily_equal_weight"]["win_rate_pct"] == 50.0


def test_audit_refuses_to_call_momentum_only_universe_v3_ready():
    payload = {
        "candidate_rows": [
            _row("2026-01-02", "1", 1.0, stock_diff=2.0),
            _row("2026-01-03", "2", 1.0, stock_diff=5.0),
            _row("2026-01-04", "3", 1.0, stock_diff=8.0),
        ]
    }

    audit = audit_v3_dataset(payload)

    assert audit["universe_audit"]["min_stock_diff_pct"] == 2.0
    assert audit["universe_audit"]["broad_enough_for_v3_comparison"] is False
    assert audit["ready_for_v3_optimisation"] is False
    assert "공정하게 비교" in audit["readiness_reasons"][0]


def test_chronological_splits_do_not_overlap_and_report_renders():
    rows = [
        _row(f"2026-01-{day:02d}", str(day), day / 10, stock_diff=-1.0 if day == 1 else 1.0)
        for day in range(1, 11)
    ]
    audit = audit_v3_dataset(
        {"since": "2026-01-01", "until": "2026-01-10", "candidate_rows": rows},
        config=V3AuditConfig(min_non_runner_share_pct=10.0),
    )

    splits = audit["chronological_splits"]
    assert splits["train"]["date_range"] == ["2026-01-01", "2026-01-06"]
    assert splits["validation"]["date_range"] == ["2026-01-07", "2026-01-08"]
    assert splits["test"]["date_range"] == ["2026-01-09", "2026-01-10"]
    report = render_v3_audit_markdown(audit)
    assert "다음 날 첫 실제 매도 가능 가격" in report
    assert "매 거래일 최소 1종목" in report
