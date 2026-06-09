from news import summarizer


def test_clean_catchup_summary_removes_raw_english_numbered_lines():
    raw = """[반도체]
- 한국어 요약
23. Telegram: 프리마켓 뉴스: IAF strikes Al-Mansuri region
IAF strikes Al-Mansuri region near the coast
- 한국어 요약
- 국내 증시 요약"""

    out = summarizer._clean_catchup_summary(raw)

    assert "Telegram:" not in out
    assert "IAF strikes" not in out
    assert out.count("한국어 요약") == 1
    assert "국내 증시 요약" in out


def test_summarize_catchup_uses_korean_fallback_for_english_heavy_ai(monkeypatch):
    monkeypatch.setattr(
        summarizer,
        "_call_ai",
        lambda *args, **kwargs: "1. Telegram: IAF strikes Al-Mansuri\n2. NVIDIA stock jumps",
    )

    out = summarizer.summarize_catchup(
        [
            "[FastStockNews] 삼성전자 HBM 공급 기대 확대",
            "[FastStockNews] 한미반도체 장비 수주 기대",
        ]
    )

    assert "Telegram:" not in out
    assert "삼성전자" in out
    assert "한미반도체" in out
