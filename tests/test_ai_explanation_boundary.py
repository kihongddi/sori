import asyncio

import pandas as pd

from stock import analyzer
from utils import ai_client


def test_openrouter_chain_keeps_only_free_models(monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL", "paid/model")
    monkeypatch.setenv("OPENROUTER_FALLBACK_1", "free/model:free")
    monkeypatch.setenv("OPENROUTER_FALLBACK_2", "another/paid-model")
    monkeypatch.setenv("OPENROUTER_FALLBACK_3", "third/paid-model")
    monkeypatch.setenv("OPENROUTER_FALLBACK_4", "fourth/paid-model")

    assert ai_client._model_chain() == ["free/model:free"]


def test_ai_failure_returns_rule_explanation(monkeypatch):
    frame = pd.DataFrame(
        {"Close": [100.0], "Open": [99.0], "High": [101.0], "Low": [98.0], "Volume": [1000]}
    )
    monkeypatch.setattr(analyzer, "get_ohlcv", lambda *args, **kwargs: frame)
    monkeypatch.setattr(analyzer, "get_fundamental", lambda *args, **kwargs: {})
    monkeypatch.setattr(analyzer, "get_investor_trading", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        analyzer,
        "get_all_indicators",
        lambda *args, **kwargs: {"rsi": 55.0, "ma_align": {"label": "정배열"}},
    )
    monkeypatch.setattr(
        analyzer,
        "analyze_overnight_setup",
        lambda *args, **kwargs: {"verdict": "종가 진입 적합", "score": 70},
    )
    monkeypatch.setattr(
        analyzer,
        "analyze_entry_discipline",
        lambda *args, **kwargs: {"summary": "계산 기준 통과", "notes": []},
    )
    monkeypatch.setattr(analyzer, "_get_learning_context", lambda: "학습 데이터 없음")
    monkeypatch.setattr(
        ai_client,
        "call_ai_with_status",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    monkeypatch.setattr(ai_client, "record_ai_replacement", lambda *args, **kwargs: None)

    result = asyncio.run(
        analyzer.analyze_swing(
            {
                "stock_code": "005930",
                "name": "삼성전자",
                "current_price": 100,
                "stock_diff": 2.0,
                "volume_ratio20": 2.0,
                "execution_strength": 110,
                "trading_hours": {"market": "코스피", "nxt": True},
            }
        )
    )

    assert "선정 근거:" in result
    assert "offline" not in result


def test_ai_worker_warning_is_collected_without_private_response_text(monkeypatch):
    import logging
    from telegram_bot import sender
    monkeypatch.setattr(analyzer, "build_swing_prompt", lambda *a, **k: "입력")
    def response(*args, **kwargs):
        logging.getLogger("sori.llm").warning("DO_NOT_COPY_PRIVATE_AI_RESPONSE")
        return ai_client.AIResult("선정 근거: 계산 자료를 확인했습니다.", ())
    monkeypatch.setattr(ai_client, "call_ai_with_status", response)
    issues = []
    scope = sender.begin_recommendation_issues(issues)
    try:
        result = asyncio.run(analyzer.analyze_swing({"stock_code": "005930", "name": "시험", "current_price": 100}))
    finally:
        sender.end_recommendation_issues(scope)
    assert "선정 근거" in result and any(item["stage"] == "AI 처리" for item in issues)
    assert "DO_NOT_COPY" not in str(issues)
