import pytest

from stock.v3_engine import V3_WEIGHTS, live_candidate_to_v3_row, select_live_v3_candidates


def _live_candidate(code: str, **extra) -> dict:
    base = {
        "stock_code": code,
        "name": f"종목{code}",
        "candidate_source": "volume_surge",
        "candidate_sources": ["volume_surge"],
        "current_price": 10_000,
        "stock_diff": 4.0,
        "trading_value": 150_000_000_000,
        "volume_ratio20": 2.5,
        "execution_strength": 100.0,
        "execution_strength_source": "trade_strength",
        "rsi": 60.0,
        "ma5": 9_800,
        "ma20": 9_600,
        "ma50": 9_300,
        "return_5d_pct": 5.0,
        "return_20d_pct": 10.0,
        "close_position_pct": 75.0,
        "legacy_bucket": "main",
        "risk_warnings": [],
        "is_sanghan": False,
        "overnight_technical": {
            "axes": {
                "trend": {"ema20": 9_600, "ema50": 9_300},
                "volatility": {"atr": {"atr_pct": 4.0}},
            },
            "levels": {"resistance_20d_high": 10_500},
            "raw": {"atr_pct": 4.0},
        },
    }
    base.update(extra)
    return base


def test_live_mapping_uses_close_only_inputs_and_source_alias():
    row = live_candidate_to_v3_row(_live_candidate("1234"))

    assert row["stock_code"] == "001234"
    assert row["entry_close"] == 10_000
    assert row["candidate_source"] == "momentum"
    assert round(row["near_high_pct"], 2) == 4.76
    assert row["atr_pct"] == 4.0


def test_live_mapping_preserves_unknown_returns_and_low_close_position():
    from stock.v3_shadow_tracker import _compact_pick

    row = live_candidate_to_v3_row(_live_candidate(
        "000001", close_position_pct=0.0, ma5_above_ma20=False,
        return_5d_pct=None, return_20d_pct=None,
    ))
    assert row["return_5d_pct"] is None
    assert row["return_20d_pct"] is None
    assert row["close_position_pct"] == 0.0
    assert row["ma5_above_ma20"] is False
    compact = _compact_pick(row)
    assert compact["return_5d_pct"] is None
    assert compact["close_position_pct"] == 0.0


def test_approved_weights_drive_live_scores_and_stored_policy(tmp_path):
    from stock.v3_scoring import V3_DEFAULT_WEIGHTS
    from stock.v3_shadow_tracker import load_v3_shadow_history, record_v3_shadow_screen

    strong_trend = _live_candidate("000001", trading_value=30_000_000_000)
    high_value = _live_candidate("000002", trading_value=300_000_000_000,
                                ma5=9_000, ma20=10_500, ma50=11_000,
                                return_5d_pct=-15, return_20d_pct=-30)
    result = select_live_v3_candidates([high_value, strong_trend])
    first, second = result["selected"]
    assert V3_WEIGHTS is V3_DEFAULT_WEIGHTS
    assert result["policy"]["weights"] == {"trend": 20, "liquidity": 0, "entry": 80, "stability": 0, "source": 0}
    assert [item["stock_code"] for item in result["selected"]] == ["000001", "000002"]
    assert first["v3_score"] == pytest.approx(round(first["v3_axes"]["trend"] * .2 + first["v3_axes"]["entry"] * .8, 4))
    assert first["v3_score"] - second["v3_score"] > 2
    assert second["v3_score"] >= 75
    path = tmp_path / "shadow.json"
    record_v3_shadow_screen("2026-11-05", v2_screened=[], v3_variants={"score_only": result}, path=path)
    stored = load_v3_shadow_history(path)["days"]["2026-11-05"]["v3_variants"]["score_only"]
    assert stored["policy"]["weights"] == result["policy"]["weights"]
    assert [item["stock_code"] for item in stored["selected"]] == ["000001", "000002"]


def test_approved_policy_limits_two_and_never_fills_second_below_75():
    from stock.v3_scoring import select_v3_for_day

    rows = [_live_candidate(code) for code in ("000001", "000002", "000003")]
    result = select_live_v3_candidates(rows)
    assert len(result["selected"]) == result["policy"]["max_regular_picks"] == 2
    assert len(select_v3_for_day([live_candidate_to_v3_row(row) for row in rows],
                                weights=V3_WEIGHTS, regular_threshold=75)) == 2
    weak = _live_candidate("000004", stock_diff=-4, rsi=30, ma5=9_000, ma20=10_500,
                           ma50=11_000, return_5d_pct=-15, return_20d_pct=-30)
    result = select_live_v3_candidates([rows[0], weak])
    assert [item["stock_code"] for item in result["selected"]] == ["000001"]
    assert result["policy"]["regular_threshold"] == 75


def test_live_selector_prefers_calm_entry_over_chase():
    calm = _live_candidate("000001", stock_diff=4.0)
    chase = _live_candidate("000002", stock_diff=12.0, trading_value=300_000_000_000)

    result = select_live_v3_candidates(
        [chase, calm],
        regular_threshold=0.0,
        max_regular_picks=1,
    )

    assert result["selected"][0]["stock_code"] == "000001"
    assert result["selected"][0]["v3_tier"] == "regular"


def test_live_selector_marks_safe_minimum_pick_as_rescue():
    result = select_live_v3_candidates(
        [_live_candidate("000001", stock_diff=-2.0)],
        regular_threshold=99.0,
    )

    assert result["minimum_pick_satisfied"] is True
    assert result["main"] == []
    assert result["risk"][0]["v3_tier"] == "rescue"
    assert any("최소 1종목 보충" in note for note in result["risk"][0]["risk_warnings"])


def test_live_selector_skips_known_same_theme_and_keeps_unknown_eligible():
    first = _live_candidate("000001", theme="반도체")
    duplicate = _live_candidate("000002", theme="반도체")
    unknown = _live_candidate("000003", theme="테마 알 수 없음", trading_value=120_000_000_000)
    result = select_live_v3_candidates([first, duplicate, unknown], regular_threshold=75)
    assert [item["stock_code"] for item in result["selected"]] == ["000001", "000003"]


def test_live_selector_can_finish_with_one_when_all_regular_picks_share_a_theme():
    rows = [_live_candidate(code, theme="반도체") for code in ("000001", "000002")]
    result = select_live_v3_candidates(rows, regular_threshold=75)
    assert [item["stock_code"] for item in result["selected"]] == ["000001"]


def test_gain_band_keeps_outside_candidate_only_as_rescue():
    result = select_live_v3_candidates(
        [_live_candidate("000001", stock_diff=1.5)],
        regular_threshold=0.0,
        regular_gain_range=(2.0, 6.0),
    )

    assert result["main"] == []
    assert result["risk"][0]["v3_tier"] == "rescue"
    assert result["policy"]["regular_gain_range"] == [2.0, 6.0]


def test_live_selector_uses_safe_reserve_before_legacy_hard_block():
    blocked = _live_candidate(
        "000001",
        legacy_bucket="ultra_high_risk",
        risk_warnings=["횡령 위험"],
    )
    safe = _live_candidate("000002", stock_diff=-2.0, trading_value=20_000_000_000)

    result = select_live_v3_candidates(
        [blocked, safe],
        regular_threshold=99.0,
    )

    assert result["selected"][0]["stock_code"] == "000002"
    assert result["selected"][0]["v3_tier"] == "rescue"


def test_live_selector_keeps_minimum_one_as_emergency_when_all_are_blocked():
    result = select_live_v3_candidates(
        [
            _live_candidate(
                "000001",
                legacy_bucket="ultra_high_risk",
                risk_warnings=["거래대금 부족"],
                trading_value=1_000_000_000,
            )
        ],
        regular_threshold=99.0,
    )

    assert result["minimum_pick_satisfied"] is True
    assert result["risk"][0]["v3_tier"] == "emergency"
    assert any("매수 전 위험 확인 필수" in note for note in result["risk"][0]["risk_warnings"])


def test_emergency_prefers_mild_liquidity_block_over_company_risk():
    company_risk = _live_candidate(
        "000001",
        legacy_bucket="ultra_high_risk",
        risk_warnings="횡령 위험",
    )
    thin_value = _live_candidate(
        "000002",
        legacy_bucket="ultra_high_risk",
        risk_warnings=["거래대금 부족 (90억)"],
        trading_value=9_000_000_000,
    )

    result = select_live_v3_candidates(
        [company_risk, thin_value],
        regular_threshold=99.0,
    )

    assert result["selected"][0]["stock_code"] == "000002"
    assert result["selected"][0]["v3_tier"] == "emergency"


def test_empty_live_input_is_reported_without_fabricating_a_stock():
    result = select_live_v3_candidates([])

    assert result["selected"] == []
    assert result["data_unavailable"] is True
    assert result["minimum_pick_satisfied"] is False


@pytest.mark.parametrize("gain", [15.0, 15.01, 29.0])
def test_daily_gain_exclusion_cannot_return_through_minimum_pick(gain):
    result = select_live_v3_candidates([_live_candidate("000001", stock_diff=gain)], regular_threshold=99)

    assert result["selected"] == []
    assert result["minimum_pick_satisfied"] is False
    assert result["data_unavailable"] is False
    assert result["scored_candidates"][0]["v3_hard_block_reasons"]


def test_daily_gain_boundary_keeps_safe_reserve_under_fifteen():
    result = select_live_v3_candidates(
        [_live_candidate("000001", stock_diff=15), _live_candidate("000002", stock_diff=14.99)],
        regular_threshold=99,
    )
    assert [item["stock_code"] for item in result["selected"]] == ["000002"]


@pytest.mark.parametrize(("wick", "expected"), [(3.99, False), (4.0, True)])
def test_upper_wick_warning_keeps_candidate_eligible(wick, expected):
    from stock.v3_shadow_tracker import _compact_pick

    result = select_live_v3_candidates([
        _live_candidate("000001", discipline_json={"levels": {"upper_wick_pct": wick}})
    ])
    pick = result["selected"][0]
    assert pick["v3_tier"] == "regular"
    assert any("윗꼬리" in note for note in pick["risk_warnings"]) is expected
    assert _compact_pick(pick)["risk_warnings"] == pick["risk_warnings"]


def test_screener_ma5_block_becomes_only_a_v3_warning(monkeypatch):
    from stock import screener

    monkeypatch.setattr(screener, "enrich_stock", lambda stock, **kwargs: dict(stock))
    monkeypatch.setattr(screener, "score_stock", lambda stock, adaptive=None: {"total": 80})
    monkeypatch.setattr(screener, "_overnight_edge_score", lambda stock: {"total": 80, "components": {}})
    stock = _live_candidate("000001", above_ma5=False, is_sanghan=False,
                            overnight_verdict="위험", overnight_score=60,
                            inv_foreign=100, inv_inst=100)

    buckets = screener.screen_stocks([stock], bucket_mode="v3_shadow")
    pick = buckets["main"][0]

    assert pick["v3_tier"] == "regular"
    assert pick["v3_hard_block_reasons"] == []
    assert buckets["filter_audit"]["thresholds"]["max_daily_gain_pct"] == 15
    assert buckets["filter_audit"]["thresholds"]["upper_wick_warning_pct"] == 4
    assert "5일선 이하에서 거래 중" in pick["risk_warnings"]
    assert sum("MA5" in note or "5일선" in note for note in pick["risk_warnings"]) == 1


@pytest.mark.parametrize("has_explicit_reasons", [True, False])
def test_soft_ma5_warning_preserves_other_legacy_blocks(has_explicit_reasons):
    stock = _live_candidate("000001", above_ma5=False, legacy_bucket="ultra_high_risk",
                            legacy_block_reasons=["종가 < MA5(10,100)", "외국인+기관 동시 매도"],
                            risk_warnings=["종가 < MA5(10,100)", "외국인+기관 동시 매도"])
    if not has_explicit_reasons:
        stock.pop("legacy_block_reasons")
    row = live_candidate_to_v3_row(stock)
    assert row["_v3_hard_block_reasons"] == ["외국인+기관 동시 매도"]
    assert "5일선 이하에서 거래 중" in row["risk_warnings"]
