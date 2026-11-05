import asyncio
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from telegram_bot import bot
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


@pytest.mark.parametrize(("is_free_tier", "expected"), [(True, 50), (False, 1000)])
def test_openrouter_key_tier_selects_official_daily_limit(monkeypatch, is_free_tier, expected):
    class _Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": {"is_free_tier": is_free_tier}}

    monkeypatch.setattr(ai_client, "OPENROUTER_API_KEY", "configured")
    monkeypatch.setattr(ai_client.time, "monotonic", lambda: 10.0)
    monkeypatch.setattr(ai_client.requests, "get", lambda *args, **kwargs: _Response())
    ai_client._openrouter_key_status_cache.clear()

    assert ai_client._openrouter_free_request_limit() == expected
    assert ai_client._openrouter_key_status_cache["request_limit"] == expected


def test_groq_reset_duration_parser():
    assert ai_client._duration_seconds("2m59.56s") == 179.56
    assert ai_client._duration_seconds("1h2m3s") == 3723
    assert ai_client._duration_seconds("7.66s") == 7.66


def test_usage_db_has_only_two_lean_tables(monkeypatch, tmp_path):
    db_path = tmp_path / "ai_usage.db"
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", db_path)

    ai_usage_store.record_request(openrouter_request_limit=50)
    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'ai_%'"
            ).fetchall()
        }
        daily_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(ai_daily_usage)").fetchall()
        }

    assert tables == {"ai_daily_usage", "ai_provider_limits"}
    assert "cache_hits" not in daily_columns
    assert "cache_misses" not in daily_columns
    assert "last_issue_at" not in daily_columns


def test_schema_is_prepared_once_per_database(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    original = ai_usage_store._create_schema
    calls = []

    def counted(conn):
        calls.append(True)
        return original(conn)

    monkeypatch.setattr(ai_usage_store, "_create_schema", counted)
    ai_usage_store.record_request(openrouter_request_limit=50)
    ai_usage_store.get_today_usage(openrouter_request_limit=50)
    ai_usage_store.record_final_failure("검사", "provider_error")

    assert len(calls) == 1


def test_usage_db_keeps_only_current_openrouter_window(monkeypatch, tmp_path):
    db_path = tmp_path / "ai_usage.db"
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", db_path)
    now = datetime(2026, 8, 25, 4, 0, tzinfo=timezone.utc)

    ai_usage_store.record_request(openrouter_request_limit=50, now=now)
    with ai_usage_store._connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO ai_daily_usage (usage_date, requests) VALUES (?, ?)",
            ("2000-01-01", 99),
        )

    usage = ai_usage_store.get_today_usage(openrouter_request_limit=50, now=now)
    with ai_usage_store._connect() as conn:
        rows = conn.execute("SELECT usage_date, requests FROM ai_daily_usage").fetchall()

    assert usage["requests"] == 1
    assert len(rows) == 1
    assert rows[0]["usage_date"] == "2026-08-25"


def test_provider_request_and_token_windows_reset_separately(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    now = datetime(2026, 8, 25, 4, 0, tzinfo=timezone.utc)
    past = (now - timedelta(seconds=1)).isoformat()
    future = (now + timedelta(minutes=5)).isoformat()
    ai_usage_store.record_request(now=now)
    ai_usage_store.update_provider_limits(
        "groq",
        request_limit=1000,
        request_remaining=0,
        token_limit=8000,
        token_remaining=0,
        reset_requests_at=past,
        reset_tokens_at=future,
    )
    for success in (True, True, True, False):
        ai_usage_store.record_provider_result("groq", "test", success=success, now=now)

    usage = ai_usage_store.get_today_usage(now=now)
    row = next(item for item in usage["provider_limits"] if item["provider"] == "groq")

    assert row["request_remaining"] == 1000
    assert row["attempts"] == 0
    assert row["successes"] == 0
    assert row["reset_requests_at"] == ""
    assert row["token_remaining"] == 0
    assert row["reset_tokens_at"] == future


def test_partial_provider_headers_preserve_previous_values(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    ai_usage_store.update_provider_limits(
        "groq",
        request_limit=1000,
        request_remaining=999,
        token_limit=8000,
        token_remaining=7500,
        reset_requests_at="2026-08-25T05:00:00+00:00",
        reset_tokens_at="2026-08-25T04:01:00+00:00",
    )

    row = ai_usage_store.update_provider_limits("groq", request_remaining=998)

    assert row["request_remaining"] == 998
    assert row["request_limit"] == 1000
    assert row["token_limit"] == 8000
    assert row["token_remaining"] == 7500
    assert row["reset_tokens_at"] == "2026-08-25T04:01:00+00:00"


def test_openrouter_limit_uses_utc_window_and_resets_next_day(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    first_day = datetime(2026, 8, 25, 4, 0, tzinfo=timezone.utc)
    next_day = datetime(2026, 8, 26, 0, 0, 1, tzinfo=timezone.utc)
    ai_usage_store.record_request(openrouter_request_limit=50, now=first_day)
    for _ in range(8):
        ai_usage_store.record_provider_result(
            "openrouter", "openrouter/free", success=False, now=first_day
        )

    first = ai_usage_store.get_today_usage(openrouter_request_limit=50, now=first_day)
    first_row = next(row for row in first["provider_limits"] if row["provider"] == "openrouter")
    reset = ai_usage_store.get_today_usage(openrouter_request_limit=50, now=next_day)
    reset_row = next(row for row in reset["provider_limits"] if row["provider"] == "openrouter")

    assert first_row["request_remaining"] == 42
    assert first["next_reset_at"].endswith("09:00 KST")
    assert reset_row["request_remaining"] == 50
    assert reset_row["attempts"] == 0
    assert reset["requests"] == 0


def test_groq_headers_are_parsed_without_writing_missing_values():
    before = datetime.now(timezone.utc)
    values = ai_client._groq_rate_limits(
        {
            "x-ratelimit-limit-requests": "1000",
            "x-ratelimit-remaining-requests": "998",
            "x-ratelimit-reset-requests": "2m59.56s",
            "x-ratelimit-limit-tokens": "8000",
            "x-ratelimit-remaining-tokens": "7500",
            "x-ratelimit-reset-tokens": "7.66s",
        }
    )
    partial = ai_client._groq_rate_limits({"x-ratelimit-remaining-requests": "997"})
    reset_dt = datetime.fromisoformat(str(values["reset_requests_at"]))

    assert values["request_remaining"] == 998
    assert values["token_remaining"] == 7500
    assert before + timedelta(seconds=178) <= reset_dt <= before + timedelta(seconds=181)
    assert partial == {"request_remaining": 997}


def test_concurrent_usage_writes_keep_exact_counts(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    ai_usage_store.record_request(openrouter_request_limit=1000)

    def record(_):
        ai_usage_store.record_provider_result("openrouter", "openrouter/free", success=True)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(record, range(40)))

    usage = ai_usage_store.get_today_usage(openrouter_request_limit=1000)
    row = next(item for item in usage["provider_limits"] if item["provider"] == "openrouter")
    assert usage["successes"] == 40
    assert row["attempts"] == 40
    assert row["successes"] == 40


def test_token_message_is_short_and_limits_are_explicit():
    usage = {
        "requests": 3,
        "successes": 1,
        "final_failures": 2,
        "replacements": 2,
        "quality_blocked": 1,
        "openrouter_attempts": 3,
        "openrouter_request_limit": 50,
        "openrouter_request_remaining": 47,
        "openrouter_tokens": 1250,
        "openrouter_token_limit": 300000,
        "next_reset_at": "2026-08-26 09:00 KST",
        "groq_attempts": 1,
        "groq_successes": 1,
        "groq_call_limit": 1000,
        "groq_request_remaining": 999,
        "groq_reset_requests_at": "2026-08-25T07:00:00+00:00",
        "groq_token_limit": 8000,
        "groq_token_remaining": 7500,
        "groq_reset_tokens_at": "2026-08-25T04:00:08+00:00",
        "last_success_at": "2026-08-25T04:00:00+00:00",
        "last_success_provider": "groq",
        "last_success_model": "openai/gpt-oss-20b",
        "last_issue_code": "format_error",
        "last_issue_context": "15시 추천 · 삼성SDI",
    }

    text = _format_ai_usage_message(usage)

    assert "요청 사용: 3 / 50회" in text
    assert "요청 남음: 47회" in text
    assert "SORI 보호 토큰: 1,250 / 300,000" in text
    assert "제공처 남은 토큰: 7,500 / 8,000" in text
    assert "08-25 13:00:00 KST · groq / openai/gpt-oss-20b" in text
    assert "정상 1개" not in text
    assert "미확인" not in text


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


def _prepare_openrouter_success(monkeypatch, tmp_path, text="정상 한국어 설명입니다."):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    monkeypatch.setattr(ai_client, "_openrouter_client", object())
    monkeypatch.setattr(ai_client, "_groq_client", None)
    monkeypatch.setattr(ai_client, "_model_chain", lambda: ["openrouter/free"])
    monkeypatch.setattr(ai_client, "_openrouter_free_request_limit", lambda: 50)
    monkeypatch.setattr(
        ai_client,
        "_call_openrouter_model",
        lambda *args, **kwargs: (text, 12),
    )
    ai_client._ai_cache.clear()


def test_ai_success_records_once_and_reuses_memory_cache(monkeypatch, tmp_path):
    _prepare_openrouter_success(monkeypatch, tmp_path)

    first = ai_client._call_ai_result("system", "user", max_tokens=30)
    second = ai_client._call_ai_result("system", "user", max_tokens=30)
    usage = ai_usage_store.get_today_usage(openrouter_request_limit=50)
    provider = next(row for row in usage["provider_limits"] if row["provider"] == "openrouter")

    assert first.text == "정상 한국어 설명입니다."
    assert second.text == first.text
    assert usage["requests"] == 2
    assert usage["successes"] == 2
    assert usage["openrouter_tokens"] == 12
    assert provider["attempts"] == 1
    assert provider["successes"] == 1


def test_ai_success_uses_two_usage_db_connections(monkeypatch, tmp_path):
    _prepare_openrouter_success(monkeypatch, tmp_path, "DB 연결을 줄인 정상 설명입니다.")
    original_connect = ai_usage_store._connect
    calls = []

    def counted_connect():
        calls.append(True)
        return original_connect()

    monkeypatch.setattr(ai_usage_store, "_connect", counted_connect)
    result = ai_client._call_ai_result("system-db-count", "user", max_tokens=20)

    assert result.text
    assert len(calls) == 2


def test_bad_openrouter_output_uses_groq_and_shared_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    monkeypatch.setattr(ai_client, "_openrouter_client", object())
    monkeypatch.setattr(ai_client, "_groq_client", object())
    monkeypatch.setattr(ai_client, "_model_chain", lambda: ["openrouter/free"])
    monkeypatch.setattr(ai_client, "_openrouter_free_request_limit", lambda: 50)
    monkeypatch.setattr(ai_client, "_groq_model", lambda: "groq/free")
    monkeypatch.setattr(
        ai_client,
        "_call_openrouter_model",
        lambda *args, **kwargs: ("이동평균선<pad><pad> de 정배열 de MACD de 골든크로스 de", 15),
    )
    monkeypatch.setattr(
        ai_client,
        "_call_groq",
        lambda *args, **kwargs: (
            "Groq가 만든 정상 한국어 설명입니다.",
            {"request_limit": 1000, "request_remaining": 999},
        ),
    )
    ai_client._ai_cache.clear()

    result = ai_client._call_ai_result("system-fallback", "user", max_tokens=30)
    usage = ai_usage_store.get_today_usage(openrouter_request_limit=50)
    providers = {row["provider"]: row for row in usage["provider_limits"]}

    assert result.text == "Groq가 만든 정상 한국어 설명입니다."
    assert usage["quality_blocked"] == 1
    assert usage["openrouter_tokens"] == 15
    assert providers["openrouter"]["attempts"] == 1
    assert providers["groq"]["attempts"] == 1
    assert providers["groq"]["successes"] == 1


def test_exhausted_openrouter_skips_external_call(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    ai_usage_store.record_request(openrouter_request_limit=50)
    with ai_usage_store._DB_LOCK, ai_usage_store._connect() as conn:
        conn.execute(
            "UPDATE ai_provider_limits SET attempts = 50, request_remaining = 0 WHERE provider = 'openrouter'"
        )
    monkeypatch.setattr(ai_client, "_openrouter_client", object())
    monkeypatch.setattr(ai_client, "_groq_client", object())
    monkeypatch.setattr(ai_client, "_openrouter_free_request_limit", lambda: 50)
    monkeypatch.setattr(
        ai_client,
        "_call_openrouter_model",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not call OpenRouter")),
    )
    monkeypatch.setattr(
        ai_client,
        "_call_groq",
        lambda *args, **kwargs: ("Groq 정상 설명입니다.", {}),
    )
    ai_client._ai_cache.clear()

    result = ai_client._call_ai_result("limit-system", "limit-user", max_tokens=20)

    assert result.text == "Groq 정상 설명입니다."


@pytest.mark.parametrize(
    ("request_remaining", "token_remaining"),
    [(0, 100), (100, 0)],
)
def test_exhausted_groq_request_or_token_skips_call(
    monkeypatch, tmp_path, request_remaining, token_remaining
):
    monkeypatch.setattr(ai_usage_store, "_DB_PATH", tmp_path / "ai_usage.db")
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    ai_usage_store.record_request(openrouter_request_limit=50)
    ai_usage_store.update_provider_limits(
        "groq",
        request_limit=1000,
        request_remaining=request_remaining,
        token_limit=8000,
        token_remaining=token_remaining,
        reset_requests_at=future,
        reset_tokens_at=future,
    )
    monkeypatch.setattr(ai_client, "_openrouter_client", None)
    monkeypatch.setattr(ai_client, "_groq_client", object())
    monkeypatch.setattr(ai_client, "_openrouter_free_request_limit", lambda: 50)
    monkeypatch.setattr(
        ai_client,
        "_call_groq",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not call Groq")),
    )
    ai_client._ai_cache.clear()

    result = ai_client._call_ai_result("groq-limit", "user", max_tokens=20)

    assert result.text is None
    assert "rate_limit" in result.issue_codes


def test_usage_tracking_failure_does_not_block_ai_result(monkeypatch, tmp_path):
    _prepare_openrouter_success(monkeypatch, tmp_path, "기록 장애와 무관한 정상 설명입니다.")
    alerts = []
    monkeypatch.setattr("telegram_bot.sender.send_message", lambda text: alerts.append(text) or True)
    monkeypatch.setattr(ai_client, "_usage_tracking_available", True)
    monkeypatch.setattr(ai_client, "_usage_tracking_alerted", False)
    monkeypatch.setattr(
        ai_usage_store,
        "record_request",
        lambda **kwargs: (_ for _ in ()).throw(sqlite3.OperationalError("locked")),
    )
    monkeypatch.setattr(
        ai_usage_store,
        "record_provider_result",
        lambda *args, **kwargs: (_ for _ in ()).throw(sqlite3.OperationalError("locked")),
    )

    result = ai_client._call_ai_result("tracking-failure", "user", max_tokens=20)

    assert result.text == "기록 장애와 무관한 정상 설명입니다."
    assert len(alerts) == 1
    assert ai_client._usage_tracking_available is False


def test_usage_tracking_retries_twice_alerts_once_and_recovers(monkeypatch):
    alerts = []
    attempts = []

    def broken_call():
        attempts.append(True)
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr("telegram_bot.sender.send_message", lambda text: alerts.append(text) or True)
    monkeypatch.setattr(ai_client, "_usage_tracking_available", True)
    monkeypatch.setattr(ai_client, "_usage_tracking_alerted", False)

    assert ai_client._safe_usage_call(broken_call) is None
    assert ai_client._safe_usage_call(broken_call) is None
    assert len(attempts) == 4
    assert len(alerts) == 1
    assert "추천과 AI 설명은 계속" in alerts[0]
    assert ai_client._usage_tracking_available is False

    assert ai_client._safe_usage_call(lambda: {"requests": 3}) == {"requests": 3}
    assert ai_client._usage_tracking_available is True
    assert ai_client._usage_tracking_alerted is False


def test_token_message_warns_when_usage_tracking_is_unavailable():
    text = _format_ai_usage_message(
        {
            "tracking_available": False,
            "openrouter_request_limit": 50,
            "openrouter_token_limit": 300000,
        }
    )

    assert "AI 사용량 기록 확인 필요" in text
    assert "숫자가 일부 빠질 수 있음" in text


class _TestMessage:
    def __init__(self):
        self.edits = []

    async def reply_text(self, text, **kwargs):
        self.edits.append(text)
        return self

    async def edit_text(self, text, **kwargs):
        self.edits.append(text)


class _TestUpdate:
    def __init__(self):
        self.message = _TestMessage()


def test_test_command_reports_actual_success_provider_and_model(monkeypatch):
    update = _TestUpdate()

    async def allow(*args, **kwargs):
        return True

    monkeypatch.setattr(bot, "_check_command_cooldown", allow)
    monkeypatch.setattr(
        ai_client,
        "call_ai_with_status",
        lambda *args, **kwargs: ai_client.AIResult("정상"),
    )
    monkeypatch.setattr(
        ai_client,
        "get_token_usage",
        lambda: {
            "primary_provider": "openrouter",
            "primary_model": "openrouter/free",
            "last_success_provider": "groq",
            "last_success_model": "openai/gpt-oss-20b",
        },
    )

    asyncio.run(bot.test_command(update, None))

    assert "Provider: groq" in update.message.edits[-1]
    assert "Model: openai/gpt-oss-20b" in update.message.edits[-1]
