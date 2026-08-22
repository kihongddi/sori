"""스크리너: 실제 종가베팅 점수 중심 추천."""

from stock.screener import TWO_WAY_MIN_RECOMMEND_SCORE, _attach_entry_guidance, screen_stocks


def _minimal_candidate(**extra):
    base = {
        "stock_code": "005930",
        "name": "테스트전자",
        "theme": "반도체",
        "theme_diff": 5.0,
        "stock_diff": 3.0,
        "catchup_gap": 2.0,
        "trading_value": 100_000_000_000,
        "volume_ratio20": 2.5,
        "rsi": 60.0,
        "above_ma5": True,
        "inv_foreign": 100,
        "inv_inst": 100,
        "is_sanghan": False,
        "news_issues": [],
        "overnight_verdict": "위험",
        "overnight_score": 45.0,
        "screen_score": 70.0,
    }
    base.update(extra)
    return base


def test_default_min_recommend_score_matches_emergency_reselection_filter():
    assert TWO_WAY_MIN_RECOMMEND_SCORE == 18.0


def test_overnight_verdict_below_floor_is_not_forced_into_recommendation(monkeypatch):
    """완화한 기본 문턱보다도 낮은 종목은 추천 수를 채우려고 넣지 않는다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 45.0},
    )
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 17.9, "components": {}, "notes": []},
    )

    buckets = screen_stocks([_minimal_candidate()], main_top_n=5, high_risk_top_n=3)
    assert len(buckets["ultra_high_risk"]) == 0
    assert buckets["main"] == []
    assert buckets["risk"] == []
    assert buckets["filter_audit"]["scanned_count"] == 1
    assert buckets["filter_audit"]["pool_counts"]["two_way_main"] == 0
    assert buckets["filter_audit"]["pool_counts"]["two_way_risk"] == 0
    assert buckets["filter_audit"]["reason_counts"]["combined"]["종가베팅 기대값 부족"] == 1


def test_default_floor_keeps_non_blocked_candidate_as_risk(monkeypatch):
    """오늘 긴급 재선정처럼 18점 이상인 비차단 후보는 위험 추천으로 남긴다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 30.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 18.0, "components": {}, "notes": []},
    )

    buckets = screen_stocks([_minimal_candidate()], main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert len(buckets["risk"]) == 1
    assert buckets["risk"][0]["bucket"] == "risk"


def test_two_way_blocks_plus_15_chase_from_recommendations(monkeypatch):
    """점수와 기술점수가 좋아도 당일 +15% 추격 자리는 추천하지 않는다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 90.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 88.0, "components": {}, "notes": []},
    )

    candidate = _minimal_candidate(
        stock_code="000015",
        name="추격금지",
        stock_diff=15.0,
        rsi=65.0,
        overnight_verdict="종가 진입 적합",
        overnight_score=88.0,
        execution_strength=130,
    )
    buckets = screen_stocks([candidate], main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert buckets["risk"] == []
    assert buckets["filter_audit"]["pool_counts"]["strict_blocked"] == 1
    assert buckets["filter_audit"]["pool_counts"]["two_way_risk"] == 0
    assert buckets["filter_audit"]["selected_counts"]["total"] == 0
    assert buckets["filter_audit"]["reason_counts"]["combined"]["추격매수 차단"] == 1
    assert buckets["filter_audit"]["thresholds"]["chase_hard_block_daily_gain"] == 15.0


def test_two_way_prefers_calm_risk_over_soft_chase_candidate(monkeypatch):
    """+12~15% 후보는 완전 삭제하지 않되 덜 오른 후보보다 뒤로 민다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    def fake_edge(stock):
        return {"total": float(stock["edge"]), "components": {}, "notes": []}

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 90.0})
    monkeypatch.setattr("stock.screener._overnight_edge_score", fake_edge)
    monkeypatch.setattr("stock.screener.TWO_WAY_MAX_RECOMMENDATIONS", 1)

    chase = _minimal_candidate(
        stock_code="000012",
        name="후순위추격",
        edge=80.0,
        stock_diff=14.2,
        overnight_verdict="위험",
        overnight_score=72.0,
    )
    calm = _minimal_candidate(
        stock_code="000006",
        name="덜오른후보",
        edge=55.0,
        stock_diff=6.0,
        overnight_verdict="위험",
        overnight_score=62.0,
    )
    buckets = screen_stocks([chase, calm], main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert len(buckets["risk"]) == 1
    assert buckets["risk"][0]["name"] == "덜오른후보"
    assert buckets["filter_audit"]["reason_counts"]["combined"]["추격매수 후순위"] == 1


def test_overnight_verdict_danger_cannot_be_main_by_legacy_score(monkeypatch):
    """기존 테마 점수가 강해도 기술엔진 위험이면 메인으로 올리지 않는다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 56.0},
    )

    candidate = _minimal_candidate(stock_diff=13.0, overnight_verdict="위험", overnight_score=52.0)
    buckets = screen_stocks([candidate], main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert len(buckets["risk"]) <= 1
    if buckets["risk"]:
        assert buckets["risk"][0]["bucket"] == "risk"
        assert buckets["risk"][0]["legacy_screen_score"] == 56.0
        assert buckets["risk"][0]["overnight_edge_score"] < 66.0


def test_no_main_does_not_promote_best_risk_as_center_candidate(monkeypatch):
    """메인이 0개여도 위험 후보를 메인으로 강제 승격하지 않는다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 54.0},
    )

    candidate = _minimal_candidate(stock_diff=18.0, overnight_verdict="위험", overnight_score=48.0)
    buckets = screen_stocks([candidate], main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert len(buckets["risk"]) <= 1
    assert buckets["filter_audit"]["main_reason_counts"].get("fallback_best", 0) == 0


def test_no_main_does_not_promote_fatal_technical_data_gap(monkeypatch):
    """기술 데이터 부족은 메인 0개여도 중심 후보로 올리지 않는다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 60.0},
    )

    candidate = _minimal_candidate(
        stock_diff=10.0,
        overnight_verdict="데이터 부족",
        overnight_score=80.0,
    )
    buckets = screen_stocks([candidate], main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert len(buckets["risk"]) == 1
    assert buckets["risk"][0]["bucket"] == "risk"
    assert buckets["filter_audit"]["pool_counts"]["two_way_main"] == 0


def test_two_way_blocks_thin_liquidity_from_risk_recommendations(monkeypatch):
    """Thin-liquidity hard blocks must not refill the risk recommendation slots."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 90.0},
    )

    candidate = _minimal_candidate(
        stock_code="005680",
        name="Samyoung Electronics",
        overnight_verdict="OK",
        overnight_score=92.0,
        stock_diff=6.0,
        trading_value=2_300_000_000,
        volume_ratio20=0.5,
        execution_strength=150,
    )
    buckets = screen_stocks([candidate], main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert buckets["risk"] == []
    assert buckets["filter_audit"]["pool_counts"]["strict_blocked"] == 1
    assert buckets["filter_audit"]["pool_counts"]["two_way_risk"] == 0
    assert buckets["filter_audit"]["selected_counts"]["total"] == 0


def test_two_way_keeps_moderate_liquidity_as_small_risk_recommendation(monkeypatch):
    """Moderate liquidity is not main-grade, but it can remain as a small risk pick."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 90.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 70.0, "components": {}, "notes": []},
    )

    candidate = _minimal_candidate(
        stock_code="000777",
        name="Moderate Liquidity",
        overnight_verdict="양호",
        overnight_score=75.0,
        stock_diff=6.0,
        trading_value=4_000_000_000,
        volume_ratio20=0.9,
        execution_strength=120,
    )
    buckets = screen_stocks([candidate], main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert len(buckets["risk"]) == 1
    assert buckets["risk"][0]["bucket"] == "risk"
    assert any("거래대금 얇음" in x for x in buckets["risk"][0]["risk_warnings"])
    assert any("거래량 약함" in x for x in buckets["risk"][0]["risk_warnings"])
    assert buckets["filter_audit"]["pool_counts"]["strict_blocked"] == 0


def test_two_way_uses_safe_reserve_to_reach_two_daily_picks(monkeypatch):
    """If only one regular pick exists, a safe reserve can fill the second slot."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    def fake_edge(stock):
        total = 70.0 if stock["stock_code"] == "000001" else 48.0
        return {"total": total, "components": {}, "notes": []}

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 41.0})
    monkeypatch.setattr("stock.screener._overnight_edge_score", fake_edge)
    monkeypatch.setattr("stock.screener.TWO_WAY_MIN_RECOMMEND_SCORE", 52.0)

    regular = _minimal_candidate(
        stock_code="000001",
        name="Regular Pick",
        overnight_verdict="양호",
        overnight_score=75.0,
        stock_diff=6.0,
        execution_strength=120,
    )
    reserve = _minimal_candidate(
        stock_code="000002",
        name="Reserve Pick",
        overnight_verdict="양호",
        overnight_score=55.0,
        stock_diff=5.0,
        trading_value=4_000_000_000,
        volume_ratio20=0.9,
        execution_strength=90,
    )
    buckets = screen_stocks([regular, reserve], main_top_n=5, high_risk_top_n=3)

    selected = buckets["main"] + buckets["risk"]
    assert len(selected) == 2
    assert any(x.get("diversification_fill") for x in selected)
    assert buckets["filter_audit"]["selected_counts"]["total"] == 2


def test_two_way_main_uses_optimized_policy(monkeypatch):
    """종가베팅 점수, +14% 이하, MA5 위, 기술엔진 정상인 종목은 main."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 41.0},
    )

    candidate = _minimal_candidate(overnight_verdict="양호", overnight_score=70.0, stock_diff=8.0)
    buckets = screen_stocks([candidate], main_top_n=5, high_risk_top_n=3)

    assert len(buckets["main"]) == 1
    assert buckets["main"][0]["bucket"] == "main"
    assert buckets["risk"] == []
    assert buckets["filter_audit"]["selected_counts"]["main"] == 1


def test_does_not_fill_slots_with_hard_blocked_candidates(monkeypatch):
    """점수 문턱을 낮춰도 강제 제외 후보로 추천 칸을 채우지 않는다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 90.0},
    )

    good = _minimal_candidate(
        stock_code="000001",
        name="좋은종가",
        overnight_verdict="종가 진입 적합",
        overnight_score=78.0,
        stock_diff=7.0,
        execution_strength=130,
    )
    bad_1 = _minimal_candidate(
        stock_code="000002",
        name="저유동성",
        overnight_verdict="위험",
        overnight_score=35.0,
        trading_value=2_000_000_000,
    )
    bad_2 = _minimal_candidate(
        stock_code="000003",
        name="5일선이탈",
        overnight_verdict="보류",
        overnight_score=42.0,
        above_ma5=False,
    )

    buckets = screen_stocks([good, bad_1, bad_2], main_top_n=5, high_risk_top_n=3)

    selected = buckets["main"] + buckets["risk"]
    assert len(selected) == 1
    assert selected[0]["name"] == "좋은종가"
    assert buckets["filter_audit"]["selected_counts"]["total"] == 1


def test_no_main_day_caps_when_all_risk_picks_are_overheated(monkeypatch):
    """메인 없이 위험 후보가 전부 당일 과열이면 0개가 아니라 최대 1개로 줄인다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    def fake_edge(stock):
        return {"total": float(stock["edge"]), "components": {}, "notes": []}

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 41.0})
    monkeypatch.setattr("stock.screener._overnight_edge_score", fake_edge)

    candidates = [
        _minimal_candidate(
            stock_code="029460",
            name="KC",
            edge=47.9,
            stock_diff=15.88,
            overnight_verdict="조건부 진입",
            overnight_score=67.0,
        ),
        _minimal_candidate(
            stock_code="095610",
            name="TES",
            edge=35.7,
            stock_diff=14.64,
            overnight_verdict="위험",
            overnight_score=74.0,
        ),
        _minimal_candidate(
            stock_code="025320",
            name="Synopex",
            edge=29.9,
            stock_diff=15.16,
            overnight_verdict="위험",
            overnight_score=60.0,
            rsi=76.2,
        ),
    ]

    buckets = screen_stocks(candidates, main_top_n=5, high_risk_top_n=3)

    assert buckets["main"] == []
    assert len(buckets["risk"]) == 1
    assert any("최대 1개 제한 추천" in x for x in buckets["risk"][0]["risk_warnings"])
    assert buckets["filter_audit"]["pool_counts"]["two_way_main"] == 0
    assert buckets["filter_audit"]["selected_counts"]["total"] == 1


def test_screen_stocks_prefers_ka10063_intraday_investor_cache(monkeypatch):
    """15:00 추천용 스크리너는 장마감후 ka10066보다 장중 ka10063 수급을 먼저 쓴다."""

    captured = {}

    def fake_enrich(stock, investor_cache=None, as_of=None):
        captured["cache"] = investor_cache
        out = _attach_entry_guidance(dict(stock), None)
        inv = investor_cache[out["stock_code"]]
        out["inv_foreign"] = inv["foreign"]
        out["inv_inst"] = inv["inst"]
        out["inv_indiv"] = inv["indiv"]
        out["investor_flow_source"] = inv["source"]
        return out

    monkeypatch.setattr("stock.kiwoom_api.is_configured", lambda: True)
    monkeypatch.setattr(
        "stock.kiwoom_api.get_intraday_investor_trading_map",
        lambda: {
            "005930": {
                "foreign": 123,
                "inst": 456,
                "indiv": 0,
                "source": "ka10063",
            }
        },
    )
    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 41.0},
    )

    buckets = screen_stocks(
        [_minimal_candidate(overnight_verdict="양호", overnight_score=70.0, stock_diff=8.0)],
        main_top_n=5,
        high_risk_top_n=3,
    )

    assert captured["cache"]["005930"]["source"] == "ka10063"
    assert buckets["main"][0]["inv_foreign"] == 123
    assert buckets["main"][0]["inv_inst"] == 456
    assert buckets["main"][0]["investor_flow_source"] == "ka10063"


def test_mixed_v2_selects_main_with_blended_score(monkeypatch):
    """혼합형 v2는 기존 점수 35% + 종가베팅 점수 65% 기준으로 main을 고른다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 70.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 60.0, "components": {}, "notes": []},
    )

    candidate = _minimal_candidate(
        stock_code="000101",
        name="Mixed Main",
        overnight_verdict="양호",
        overnight_score=70.0,
        stock_diff=6.0,
        execution_strength=110,
    )
    buckets = screen_stocks([candidate], bucket_mode="mixed_v2")

    assert len(buckets["main"]) == 1
    assert buckets["main"][0]["selection_engine"] == "mixed_v2"
    assert buckets["main"][0]["main_selection_reason"] == "mixed_v2_basic"
    assert buckets["main"][0]["mixed_v2_score"] == 63.5
    assert buckets["filter_audit"]["mode"] == "mixed_v2"
    assert buckets["filter_audit"]["thresholds"]["legacy_weight"] == 0.35
    assert buckets["filter_audit"]["thresholds"]["edge_weight"] == 0.65


def test_mixed_v2_keeps_non_main_as_risk_without_skipping(monkeypatch):
    """메인 미달이어도 v2 추천 하한을 넘으면 risk로 남겨 매일매매 후보가 된다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 45.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 50.0, "components": {}, "notes": []},
    )

    candidate = _minimal_candidate(
        stock_code="000102",
        name="Mixed Risk",
        overnight_verdict="양호",
        overnight_score=60.0,
        stock_diff=5.0,
        execution_strength=95,
    )
    buckets = screen_stocks([candidate], bucket_mode="mixed_v2")

    assert buckets["main"] == []
    assert len(buckets["risk"]) == 1
    assert buckets["risk"][0]["mixed_v2_bucket"] == "risk"
    assert buckets["filter_audit"]["selected_counts"]["total"] == 1


def test_mixed_v2_uses_daily_fill_to_avoid_empty_recommendation(monkeypatch):
    """v2는 독성 후보가 아니면 추천 하한 아래에서도 매일매매 1픽 보강을 허용한다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 40.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 30.0, "components": {}, "notes": []},
    )

    candidate = _minimal_candidate(
        stock_code="000103",
        name="Daily Fill",
        overnight_verdict="양호",
        overnight_score=55.0,
        stock_diff=4.0,
        trading_value=4_000_000_000,
        volume_ratio20=0.8,
        execution_strength=80,
    )
    buckets = screen_stocks([candidate], bucket_mode="mixed_v2")

    assert buckets["main"] == []
    assert len(buckets["risk"]) == 1
    assert buckets["risk"][0]["mixed_v2_bucket"] == "daily_fill"
    assert buckets["risk"][0]["main_selection_reason"] == "mixed_v2_daily_fill"
    assert any("매일매매" in x for x in buckets["risk"][0]["risk_warnings"])


def test_v3_shadow_mode_guarantees_one_pick_without_changing_default(monkeypatch):
    """V3는 명시적인 그림자 모드에서만 현재 후보를 고르고 최소 1픽을 기록한다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 70.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 70.0, "components": {}, "notes": []},
    )

    candidate = _minimal_candidate(
        stock_code="000201",
        name="V3 Shadow",
        current_price=10_000,
        stock_diff=4.0,
        trading_value=150_000_000_000,
        volume_ratio20=2.5,
        overnight_verdict="양호",
        overnight_score=70.0,
        execution_strength=100,
        execution_strength_source="trade_strength",
        ma5=9_800,
        overnight_technical={
            "axes": {
                "trend": {"ema20": 9_600, "ema50": 9_300},
                "volatility": {"atr": {"atr_pct": 4.0}},
            },
            "levels": {"resistance_20d_high": 10_500},
            "raw": {"atr_pct": 4.0},
        },
    )

    buckets = screen_stocks([candidate], bucket_mode="v3_shadow")

    assert len(buckets["main"]) + len(buckets["risk"]) >= 1
    assert buckets["filter_audit"]["mode"] == "v3_shadow"
    assert buckets["filter_audit"]["thresholds"]["status"] == "shadow_only"
    assert buckets["filter_audit"]["thresholds"]["minimum_daily_picks"] == 1
    assert set(buckets["v3_shadow_variants"]) == {
        "score_only",
        "gain_2_6",
        "gain_2_6_t80",
    }


def test_mixed_v2_can_attach_three_unsent_v3_shadow_variants(monkeypatch):
    """운영 V2를 바꾸지 않고 같은 후보로 V3 A/B/C를 함께 계산한다."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 70.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 70.0, "components": {}, "notes": []},
    )
    candidate = _minimal_candidate(
        stock_code="000202",
        name="V2 유지",
        current_price=10_000,
        stock_diff=1.5,
        trading_value=150_000_000_000,
        volume_ratio20=2.5,
        overnight_verdict="양호",
        overnight_score=70.0,
        execution_strength=100,
        execution_strength_source="trade_strength",
        ma5=9_800,
        overnight_technical={
            "axes": {
                "trend": {"ema20": 9_600, "ema50": 9_300},
                "volatility": {"atr": {"atr_pct": 4.0}},
            },
            "levels": {"resistance_20d_high": 10_500},
            "raw": {"atr_pct": 4.0},
        },
    )

    buckets = screen_stocks(
        [candidate],
        bucket_mode="mixed_v2",
        include_v3_shadow=True,
    )

    assert buckets["filter_audit"]["mode"] == "mixed_v2"
    assert len(buckets["main"]) + len(buckets["risk"]) == 1
    variants = buckets["v3_shadow_variants"]
    assert variants["score_only"]["selected"][0]["v3_tier"] == "regular"
    assert variants["gain_2_6"]["selected"][0]["v3_tier"] == "rescue"
    assert variants["gain_2_6_t80"]["selected"][0]["v3_tier"] == "rescue"
    assert variants["gain_2_6_t80"]["policy"]["regular_threshold"] == 80.0


def test_v3_shadow_failure_never_breaks_operational_mixed_v2(monkeypatch):
    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr("stock.screener.score_stock", lambda s, texts, adaptive=None: {"total": 70.0})
    monkeypatch.setattr(
        "stock.screener._overnight_edge_score",
        lambda _s: {"total": 70.0, "components": {}, "notes": []},
    )
    monkeypatch.setattr(
        "stock.screener.select_live_v3_candidates",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("shadow only failure")),
    )
    candidate = _minimal_candidate(
        overnight_verdict="양호",
        overnight_score=70.0,
        stock_diff=4.0,
        execution_strength=100,
    )

    buckets = screen_stocks(
        [candidate],
        bucket_mode="mixed_v2",
        include_v3_shadow=True,
    )

    assert len(buckets["main"]) + len(buckets["risk"]) == 1
    assert "v3_shadow_variants" not in buckets
