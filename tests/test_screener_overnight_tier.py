"""스크리너: 오버나이트 '위험' 단독 → high_risk (ultra 아님)."""

from stock.screener import _attach_entry_guidance, screen_stocks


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


def test_overnight_verdict_only_goes_high_risk(monkeypatch):
    """오버나이트 위험만 있으면 ultra가 아니라 high_risk."""

    def fake_enrich(stock, investor_cache=None, as_of=None):
        return _attach_entry_guidance(dict(stock), None)

    monkeypatch.setattr("stock.screener.enrich_stock", fake_enrich)
    monkeypatch.setattr("stock.screener.lookup_news_digest", lambda _n: None)
    monkeypatch.setattr("stock.screener._fallback_issues_from_news_search", lambda *a, **k: [])
    monkeypatch.setattr("stock.screener.get_blended_adaptive_weight_adjustments", lambda: None)
    monkeypatch.setattr(
        "stock.screener.score_stock",
        lambda s, texts, adaptive=None: {"total": 70.0},
    )

    buckets = screen_stocks([_minimal_candidate()], main_top_n=5, high_risk_top_n=3)
    assert len(buckets["ultra_high_risk"]) == 0
    assert len(buckets["high_risk"]) == 1
    assert buckets["high_risk"][0]["overnight_verdict"] == "위험"
    assert buckets["high_risk"][0]["screen_score"] == 70.0
    assert "entry_guidance" in buckets["high_risk"][0]
    assert "discipline_notes" in buckets["high_risk"][0]
