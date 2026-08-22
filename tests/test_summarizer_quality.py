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


def test_call_ai_retries_next_model_when_output_has_special_tokens(monkeypatch):
    calls = []

    monkeypatch.setattr(summarizer, "_openrouter_client", object())
    monkeypatch.setattr(summarizer, "_groq_client", None)
    monkeypatch.setattr(summarizer, "_has_budget", lambda max_tokens: True)
    monkeypatch.setattr(summarizer, "_model_chain", lambda: ["bad-model", "good-model"])
    summarizer._ai_cache.clear()

    def fake_call_model(model, system, user, max_tokens):
        calls.append(model)
        if model == "bad-model":
            return "오버나이트 진입 판단: 매수 적합\n이동평균선<pad><pad> de 정배열 de"
        return "오버나이트 진입 판단: 매수 적합\n목표가는 29,650원이며 손절은 27,360원입니다."

    monkeypatch.setattr(summarizer, "_call_openrouter_model", fake_call_model)

    out = summarizer.call_ai("system", "user", max_tokens=200, alert_on_fail=False)

    assert calls == ["bad-model", "good-model"]
    assert "<pad>" not in out
    assert "목표가는 29,650원" in out


def test_call_ai_retries_next_model_when_output_contains_prompt_draft(monkeypatch):
    calls = []

    monkeypatch.setattr(summarizer, "_openrouter_client", object())
    monkeypatch.setattr(summarizer, "_groq_client", None)
    monkeypatch.setattr(summarizer, "_has_budget", lambda max_tokens: True)
    monkeypatch.setattr(summarizer, "_model_chain", lambda: ["draft-model", "good-model"])
    summarizer._ai_cache.clear()

    def fake_call_model(model, system, user, max_tokens):
        calls.append(model)
        if model == "draft-model":
            return "Structure: We must keep each section 2-3 sentences. Let's outline the full report."
        return "오버나이트 진입 판단: 매수 적합\n거래량과 종가 위치가 양호합니다."

    monkeypatch.setattr(summarizer, "_call_openrouter_model", fake_call_model)

    out = summarizer.call_ai("system", "prompt-draft-retry", max_tokens=200, alert_on_fail=False)

    assert calls == ["draft-model", "good-model"]
    assert out.startswith("오버나이트 진입 판단: 매수 적합")


def test_call_ai_discards_cached_prompt_draft(monkeypatch):
    monkeypatch.setattr(summarizer, "_openrouter_client", object())
    monkeypatch.setattr(summarizer, "_groq_client", None)
    monkeypatch.setattr(summarizer, "_has_budget", lambda max_tokens: True)
    monkeypatch.setattr(summarizer, "_model_chain", lambda: ["good-model"])
    summarizer._ai_cache.clear()

    cache_key = summarizer._cache_key("system", "cached-draft", 200)
    summarizer._cache_set(
        cache_key,
        "Structure: We must keep each section 2-3 sentences. Let's draft the report.",
    )
    monkeypatch.setattr(
        summarizer,
        "_call_openrouter_model",
        lambda *args: "오버나이트 진입 판단: 매수 적합\n한국어 분석 본문입니다.",
    )

    out = summarizer.call_ai("system", "cached-draft", max_tokens=200, alert_on_fail=False)

    assert out.endswith("한국어 분석 본문입니다.")


def test_model_chain_skips_openrouter_free_by_default(monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL", "openrouter/free")
    monkeypatch.delenv("OPENROUTER_ALLOW_META_MODEL", raising=False)

    chain = summarizer._model_chain()

    assert "openrouter/free" not in chain
    assert chain


def test_groq_fallback_success_never_sends_provider_status_dm(monkeypatch):
    import telegram_bot.sender as sender

    summarizer._ai_cache.clear()
    monkeypatch.setattr(summarizer, "_openrouter_client", None)
    monkeypatch.setattr(summarizer, "_groq_client", object())
    monkeypatch.setattr(
        summarizer,
        "_call_groq",
        lambda *args, **kwargs: "한국어 대체 분석 결과입니다.",
    )
    monkeypatch.setattr(
        sender,
        "send_message",
        lambda _text: (_ for _ in ()).throw(AssertionError("provider status must stay in log")),
    )

    out = summarizer.call_ai("system", "groq-log-only", max_tokens=100, alert_on_fail=True)

    assert out == "한국어 대체 분석 결과입니다."


def test_all_model_failure_returns_none_without_technical_dm(monkeypatch):
    import telegram_bot.sender as sender

    summarizer._ai_cache.clear()
    monkeypatch.setattr(summarizer, "_openrouter_client", None)
    monkeypatch.setattr(summarizer, "_groq_client", object())
    monkeypatch.setattr(summarizer, "_call_groq", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        sender,
        "send_message",
        lambda _text: (_ for _ in ()).throw(AssertionError("technical failure must stay in log")),
    )

    assert summarizer.call_ai("system", "all-failed-log-only", max_tokens=100, alert_on_fail=True) is None
