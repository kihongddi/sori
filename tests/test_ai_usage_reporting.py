from datetime import datetime, timedelta, timezone
import time

from telegram_bot.bot import _format_ai_usage_message
from telegram_bot.sender import format_ai_issue_message
from utils import ai_client, ai_usage_store


def test_openrouter_official_free_router_is_allowed(monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL", "openrouter/free")
    monkeypatch.setenv("OPENROUTER_FALLBACK_1", "paid/model")
    monkeypatch.setenv("OPENROUTER_FALLBACK_2", "free/model:free")
    monkeypatch.delenv("OPENROUTER_FALLBACK_3", raising=False)
    monkeypatch.delenv("OPENROUTER_FALLBACK_4", raising=False)

    assert ai_client._model_chain() == ["openrouter/free", "free/model:free"]


def test_retired_groq_default_is_mapped_without_editing_env(monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")

    assert ai_client._groq_model() == "openai/gpt-oss-20b"


def test_groq_reset_duration_parser():
    assert ai_client._duration_seconds("2m59.56s") == 179.56
    assert ai_client._duration_seconds("1h2m3s") == 3723
    assert ai_client._duration_seconds("7.66s") == 7.66


def test_usage_db_keeps_only_current_openrouter_window(monkeypatch, tmp_path):
    db_path = tmp_path / "ai_usage.db"
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", db_path)

    ai_usage_store.record_request(cache_hit=False)
    ai_usage_store.record_request(cache_hit=True, cached_success=True)
    ai_usage_store.increment_provider_counters("openrouter", attempts=3)
    with ai_usage_store._connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO ai_daily_usage (usage_date, requests) VALUES (?, ?)",
            ("2000-01-01", 99),
        )

    usage = ai_usage_store.get_today_usage()
    with ai_usage_store._connect() as conn:
        rows = conn.execute("SELECT usage_date, requests FROM ai_daily_usage").fetchall()

    assert usage["requests"] == 2
    provider = next(row for row in usage["provider_limits"] if row["provider"] == "openrouter")
    assert provider["attempts"] == 3
    assert len(rows) == 1
    assert rows[0]["usage_date"] == datetime.now(timezone.utc).date().isoformat()


def test_provider_limit_row_is_overwritten_and_expired_window_is_reset(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    ai_usage_store.update_provider_limits(
        "groq",
        request_limit=1000,
        request_remaining=0,
        reset_requests_at=past,
    )
    ai_usage_store.increment_provider_counters(
        "groq",
        attempts=4,
        successes=3,
        failures=1,
    )
    ai_usage_store.update_provider_limits(
        "groq",
        request_limit=1000,
        request_remaining=0,
        reset_requests_at=past,
    )

    usage = ai_usage_store.get_today_usage()
    rows = [row for row in usage["provider_limits"] if row["provider"] == "groq"]

    assert len(rows) == 1
    assert rows[0]["request_remaining"] == 1000
    assert rows[0]["attempts"] == 0
    assert rows[0]["successes"] == 0
    assert rows[0]["failures"] == 0
    assert rows[0]["reset_requests_at"] == ""


def test_openrouter_limit_uses_utc_window_and_keeps_one_row(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    monkeypatch.setattr(ai_client, "OPENROUTER_API_KEY", "")
    ai_client._openrouter_key_status_cache.clear()
    ai_client._openrouter_key_status_cache.update(
        checked_at=time.monotonic(),
        request_limit=50,
    )

    ai_client._refresh_openrouter_provider_limit(7)
    ai_client._refresh_openrouter_provider_limit(8)
    usage = ai_usage_store.get_today_usage()
    rows = [row for row in usage["provider_limits"] if row["provider"] == "openrouter"]

    assert len(rows) == 1
    assert rows[0]["request_limit"] == 50
    assert rows[0]["request_remaining"] == 42
    assert usage["next_reset_at"].endswith("09:00 KST")


def test_groq_headers_control_rolling_reset_window(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    before = datetime.now(timezone.utc)

    ai_client._record_groq_rate_headers(
        {
            "x-ratelimit-limit-requests": "1000",
            "x-ratelimit-remaining-requests": "998",
            "x-ratelimit-reset-requests": "2m59.56s",
            "x-ratelimit-limit-tokens": "8000",
            "x-ratelimit-remaining-tokens": "7500",
            "x-ratelimit-reset-tokens": "7.66s",
        }
    )
    usage = ai_usage_store.get_today_usage()
    row = next(row for row in usage["provider_limits"] if row["provider"] == "groq")
    reset_dt = datetime.fromisoformat(row["reset_requests_at"])

    assert row["request_remaining"] == 998
    assert row["token_remaining"] == 7500
    # DB에는 초 단위까지만 저장하므로 소수점 절삭 1초를 허용한다.
    assert before + timedelta(seconds=178) <= reset_dt <= before + timedelta(seconds=181)


def test_token_message_is_short_and_provider_resets_are_separate():
    usage = {
        "requests": 3,
        "successes": 0,
        "final_failures": 3,
        "replacements": 3,
        "quality_blocked": 3,
        "primary_model": "openrouter/free",
        "fallback_models": [],
        "models": [
            {
                "provider": "openrouter",
                "model": "openrouter/free",
                "status": "quality_error",
            }
        ],
        "openrouter_attempts": 3,
        "openrouter_request_limit": 50,
        "openrouter_request_remaining": 47,
        "openrouter_successes": 0,
        "next_reset_at": "2026-08-25 09:00 KST",
        "groq_attempts": 1,
        "groq_successes": 0,
        "groq_call_limit": 1000,
        "groq_request_remaining": 999,
        "groq_reset_requests_at": "2026-08-24T07:00:00+00:00",
        "last_issue_code": "format_error",
        "last_issue_context": "15시 추천 · 삼성SDI",
    }

    text = _format_ai_usage_message(usage)

    assert "무료 요청: 3 / 50회" in text
    assert "초기화: 2026-08-25 09:00 KST" in text
    assert "제공처 남은 요청: 999 / 1,000회" in text
    assert "Groq 응답 헤더 확인 전" not in text
    assert "프롬프트" not in text


def test_ai_issue_dm_explains_location_reason_and_replacement():
    text = format_ai_issue_message(
        "15시 추천 설명",
        targets=["삼성SDI", "녹십자"],
        reasons=["AI 응답 형식 오류"],
    )

    assert "15시 추천 설명" in text
    assert "삼성SDI, 녹십자" in text
    assert "AI 응답 형식 오류" in text
    assert "계산된 수치 설명으로 대신 전송" in text
    assert "종목 선정에는 영향 없음" in text


def test_ai_success_records_once_and_reuses_memory_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    monkeypatch.setattr(ai_client, "_openrouter_client", object())
    monkeypatch.setattr(ai_client, "_groq_client", None)
    monkeypatch.setattr(ai_client, "_model_chain", lambda: ["openrouter/free"])
    monkeypatch.setattr(
        ai_client,
        "_call_openrouter_model",
        lambda *args, **kwargs: ("정상 한국어 설명입니다.", 12),
    )
    ai_client._ai_cache.clear()

    first = ai_client._call_ai_result("system", "user", max_tokens=30)
    second = ai_client._call_ai_result("system", "user", max_tokens=30)
    usage = ai_usage_store.get_today_usage()
    provider = next(row for row in usage["provider_limits"] if row["provider"] == "openrouter")

    assert first.text == "정상 한국어 설명입니다."
    assert second.text == first.text
    assert usage["requests"] == 2
    assert usage["successes"] == 2
    assert usage["cache_hits"] == 1
    assert usage["cache_misses"] == 1
    assert usage["openrouter_tokens"] == 12
    assert provider["attempts"] == 1
    assert provider["successes"] == 1


def test_ai_success_uses_at_most_four_usage_db_connections(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    monkeypatch.setattr(ai_client, "_openrouter_client", object())
    monkeypatch.setattr(ai_client, "_groq_client", None)
    monkeypatch.setattr(ai_client, "_model_chain", lambda: ["openrouter/free"])
    monkeypatch.setattr(
        ai_client,
        "_call_openrouter_model",
        lambda *args, **kwargs: ("중복 기록을 줄인 정상 설명입니다.", 10),
    )
    ai_client._ai_cache.clear()
    original_connect = ai_usage_store._connect
    connect_calls = []

    def counted_connect():
        connect_calls.append(True)
        return original_connect()

    monkeypatch.setattr(ai_usage_store, "_connect", counted_connect)

    result = ai_client._call_ai_result("system-db-count", "user", max_tokens=20)

    assert result.text
    assert len(connect_calls) <= 4


def test_bad_openrouter_output_uses_groq_and_shared_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    monkeypatch.setattr(ai_client, "_openrouter_client", object())
    monkeypatch.setattr(ai_client, "_groq_client", object())
    monkeypatch.setattr(ai_client, "_model_chain", lambda: ["openrouter/free"])
    monkeypatch.setattr(ai_client, "_groq_model", lambda: "groq/free")
    monkeypatch.setattr(
        ai_client,
        "_call_openrouter_model",
        lambda *args, **kwargs: ("이동평균선<pad><pad> de 정배열 de MACD de 골든크로스 de", 15),
    )
    monkeypatch.setattr(
        ai_client,
        "_call_groq",
        lambda *args, **kwargs: "Groq가 만든 정상 한국어 설명입니다.",
    )
    ai_client._ai_cache.clear()

    result = ai_client._call_ai_result("system-fallback", "user", max_tokens=30)
    usage = ai_usage_store.get_today_usage()
    providers = {row["provider"]: row for row in usage["provider_limits"]}

    assert result.text == "Groq가 만든 정상 한국어 설명입니다."
    assert usage["quality_blocked"] == 1
    assert usage["openrouter_tokens"] == 15
    assert providers["openrouter"]["failures"] == 1
    assert providers["groq"]["attempts"] == 1
    assert providers["groq"]["successes"] == 1
