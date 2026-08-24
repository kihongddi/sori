"""AI 사용 현황을 프로세스 재시작과 관계없이 보관한다.

프롬프트, 응답 본문, API 키와 원문 오류는 저장하지 않는다. 사용자가 알아야 할
날짜별 숫자와 짧은 오류 분류만 SQLite에 남긴다.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "ai_usage.db"
_KST = ZoneInfo("Asia/Seoul")

_COUNTER_COLUMNS = {
    "requests",
    "successes",
    "final_failures",
    "replacements",
    "quality_blocked",
    "openrouter_tokens",
    "cache_hits",
    "cache_misses",
}


def _now_text() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today_text() -> str:
    # OpenRouter의 일일 제한 기준과 맞춘 UTC 날짜다.
    return datetime.now(timezone.utc).date().isoformat()


def _next_openrouter_reset() -> datetime:
    now_utc = datetime.now(timezone.utc)
    return datetime.combine(
        now_utc.date() + timedelta(days=1),
        time.min,
        tzinfo=timezone.utc,
    )


def next_openrouter_reset_at() -> str:
    """OpenRouter의 다음 UTC 일일 초기화 시각을 저장용 형식으로 반환한다."""
    return _next_openrouter_reset().isoformat(timespec="seconds")


def _next_reset_text() -> str:
    return _next_openrouter_reset().astimezone(_KST).strftime("%Y-%m-%d %H:%M KST")


def _connect() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_daily_usage (
            usage_date TEXT PRIMARY KEY,
            requests INTEGER NOT NULL DEFAULT 0,
            successes INTEGER NOT NULL DEFAULT 0,
            final_failures INTEGER NOT NULL DEFAULT 0,
            replacements INTEGER NOT NULL DEFAULT 0,
            quality_blocked INTEGER NOT NULL DEFAULT 0,
            openrouter_tokens INTEGER NOT NULL DEFAULT 0,
            cache_hits INTEGER NOT NULL DEFAULT 0,
            cache_misses INTEGER NOT NULL DEFAULT 0,
            last_success_provider TEXT NOT NULL DEFAULT '',
            last_success_model TEXT NOT NULL DEFAULT '',
            last_success_at TEXT NOT NULL DEFAULT '',
            last_issue_context TEXT NOT NULL DEFAULT '',
            last_issue_code TEXT NOT NULL DEFAULT '',
            last_issue_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_model_health (
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            status TEXT NOT NULL,
            issue_code TEXT NOT NULL DEFAULT '',
            checked_at TEXT NOT NULL,
            PRIMARY KEY (provider, model)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_provider_limits (
            provider TEXT PRIMARY KEY,
            request_limit INTEGER,
            request_remaining INTEGER,
            token_limit INTEGER,
            token_remaining INTEGER,
            attempts INTEGER NOT NULL DEFAULT 0,
            successes INTEGER NOT NULL DEFAULT 0,
            failures INTEGER NOT NULL DEFAULT 0,
            reset_requests_at TEXT NOT NULL DEFAULT '',
            reset_tokens_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    # 기존 로컬 DB도 데이터 삭제 없이 새 제공처별 숫자 열을 갖게 한다.
    provider_columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(ai_provider_limits)").fetchall()
    }
    for column in ("attempts", "successes", "failures"):
        if column not in provider_columns:
            conn.execute(
                f"ALTER TABLE ai_provider_limits ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
            )
    # 이 DB는 장기 통계가 아니라 현재 무료 사용 주기용이다. 날짜가 바뀌면
    # OpenRouter의 이전 UTC 날짜 숫자를 버려 파일이 계속 커지지 않게 한다.
    conn.execute("DELETE FROM ai_daily_usage WHERE usage_date <> ?", (_today_text(),))
    # 모델은 행을 덮어쓰며, 설정 변경이 반복돼도 최근 20개만 남긴다.
    conn.execute(
        "DELETE FROM ai_model_health WHERE rowid NOT IN "
        "(SELECT rowid FROM ai_model_health ORDER BY checked_at DESC LIMIT 20)"
    )
    # OpenRouter는 UTC 자정, Groq는 마지막 응답 헤더가 알려준 시각에
    # 제공처별 카운터를 비운다. 초기화 시각은 한 번 처리한 뒤 지운다.
    now_text = _now_text()
    conn.execute(
        """
        UPDATE ai_provider_limits
        SET request_remaining = request_limit,
            attempts = 0,
            successes = 0,
            failures = 0,
            reset_requests_at = '',
            updated_at = ?
        WHERE reset_requests_at <> '' AND reset_requests_at <= ?
        """,
        (now_text, now_text),
    )
    conn.execute(
        """
        UPDATE ai_provider_limits
        SET token_remaining = token_limit,
            reset_tokens_at = '',
            updated_at = ?
        WHERE reset_tokens_at <> '' AND reset_tokens_at <= ?
        """,
        (now_text, now_text),
    )
    conn.commit()
    return conn


def increment_counters(**deltas: int) -> None:
    """오늘 숫자를 원자적으로 더한다. 알 수 없는 열은 무시한다."""
    clean = {
        key: int(value)
        for key, value in deltas.items()
        if key in _COUNTER_COLUMNS and int(value) != 0
    }
    if not clean:
        return
    with _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)",
            (_today_text(),),
        )
        assignments = ", ".join(f"{key} = {key} + ?" for key in clean)
        conn.execute(
            f"UPDATE ai_daily_usage SET {assignments} WHERE usage_date = ?",
            (*clean.values(), _today_text()),
        )


def record_request(*, cache_hit: bool, cached_success: bool = False) -> None:
    """AI 요청·캐시 결과를 한 번의 DB 작업으로 기록한다."""
    deltas = {
        "requests": 1,
        "cache_hits" if cache_hit else "cache_misses": 1,
    }
    if cached_success:
        deltas["successes"] = 1
    increment_counters(**deltas)


def _upsert_model_status(
    conn: sqlite3.Connection,
    provider: str,
    model: str,
    status: str,
    issue_code: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO ai_model_health (provider, model, status, issue_code, checked_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(provider, model) DO UPDATE SET
            status = excluded.status,
            issue_code = excluded.issue_code,
            checked_at = excluded.checked_at
        """,
        (str(provider), str(model), str(status), str(issue_code), _now_text()),
    )


def update_provider_limits(
    provider: str,
    *,
    request_limit: int | None = None,
    request_remaining: int | None = None,
    token_limit: int | None = None,
    token_remaining: int | None = None,
    reset_requests_at: str = "",
    reset_tokens_at: str = "",
) -> None:
    """제공처가 알려준 현재 제한 창을 한 행에 덮어쓴다."""
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO ai_provider_limits (
                provider, request_limit, request_remaining,
                token_limit, token_remaining,
                reset_requests_at, reset_tokens_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider) DO UPDATE SET
                request_limit = excluded.request_limit,
                request_remaining = excluded.request_remaining,
                token_limit = excluded.token_limit,
                token_remaining = excluded.token_remaining,
                reset_requests_at = excluded.reset_requests_at,
                reset_tokens_at = excluded.reset_tokens_at,
                updated_at = excluded.updated_at
            """,
            (
                str(provider),
                request_limit,
                request_remaining,
                token_limit,
                token_remaining,
                str(reset_requests_at or ""),
                str(reset_tokens_at or ""),
                _now_text(),
            ),
        )


def increment_provider_counters(
    provider: str,
    *,
    attempts: int = 0,
    successes: int = 0,
    failures: int = 0,
) -> None:
    """각 제공처의 현재 제한 창에서만 쓰는 숫자를 더한다."""
    clean_attempts = max(0, int(attempts))
    clean_successes = max(0, int(successes))
    clean_failures = max(0, int(failures))
    if not any((clean_attempts, clean_successes, clean_failures)):
        return
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO ai_provider_limits (
                provider, attempts, successes, failures, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(provider) DO UPDATE SET
                attempts = attempts + excluded.attempts,
                successes = successes + excluded.successes,
                failures = failures + excluded.failures,
                updated_at = excluded.updated_at
            """,
            (
                str(provider),
                clean_attempts,
                clean_successes,
                clean_failures,
                _now_text(),
            ),
        )


def record_provider_success(
    provider: str,
    model: str,
    *,
    tokens: int = 0,
) -> int:
    """제공처 성공·모델 상태·토큰을 한 번에 기록하고 누적 토큰을 반환한다."""
    provider_name = str(provider)
    token_delta = max(0, int(tokens)) if provider_name == "openrouter" else 0
    now = _now_text()
    with _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)",
            (_today_text(),),
        )
        conn.execute(
            """
            UPDATE ai_daily_usage
            SET successes = successes + 1,
                openrouter_tokens = openrouter_tokens + ?,
                last_success_provider = ?,
                last_success_model = ?,
                last_success_at = ?
            WHERE usage_date = ?
            """,
            (token_delta, provider_name, str(model), now, _today_text()),
        )
        conn.execute(
            """
            INSERT INTO ai_provider_limits (
                provider, successes, updated_at
            ) VALUES (?, 1, ?)
            ON CONFLICT(provider) DO UPDATE SET
                successes = successes + 1,
                updated_at = excluded.updated_at
            """,
            (provider_name, now),
        )
        _upsert_model_status(conn, provider_name, model, "ok", "")
        row = conn.execute(
            "SELECT openrouter_tokens FROM ai_daily_usage WHERE usage_date = ?",
            (_today_text(),),
        ).fetchone()
    return int(row[0] if row is not None else 0)


def record_provider_failure(
    provider: str,
    model: str,
    status: str,
    issue_code: str,
    *,
    quality_blocked: bool = False,
    tokens: int = 0,
) -> None:
    """제공처 실패·모델 상태·형식 차단을 한 번의 DB 작업으로 기록한다."""
    provider_name = str(provider)
    token_delta = max(0, int(tokens)) if provider_name == "openrouter" else 0
    now = _now_text()
    with _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)",
            (_today_text(),),
        )
        if quality_blocked:
            conn.execute(
                "UPDATE ai_daily_usage SET quality_blocked = quality_blocked + 1 WHERE usage_date = ?",
                (_today_text(),),
            )
        if token_delta:
            conn.execute(
                "UPDATE ai_daily_usage SET openrouter_tokens = openrouter_tokens + ? WHERE usage_date = ?",
                (token_delta, _today_text()),
            )
        conn.execute(
            """
            INSERT INTO ai_provider_limits (
                provider, failures, updated_at
            ) VALUES (?, 1, ?)
            ON CONFLICT(provider) DO UPDATE SET
                failures = failures + 1,
                updated_at = excluded.updated_at
            """,
            (provider_name, now),
        )
        _upsert_model_status(conn, provider_name, model, status, issue_code)


def _provider_limit_rows(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM ai_provider_limits ORDER BY provider"
    ).fetchall()
    now = datetime.now(timezone.utc)
    result: list[dict] = []
    for raw in rows:
        row = dict(raw)
        reset_requests_at = str(row.get("reset_requests_at") or "")
        if reset_requests_at:
            try:
                reset_dt = datetime.fromisoformat(reset_requests_at.replace("Z", "+00:00"))
                if reset_dt <= now:
                    row["request_remaining"] = row.get("request_limit")
            except ValueError:
                pass
        reset_tokens_at = str(row.get("reset_tokens_at") or "")
        if reset_tokens_at:
            try:
                reset_dt = datetime.fromisoformat(reset_tokens_at.replace("Z", "+00:00"))
                if reset_dt <= now:
                    row["token_remaining"] = row.get("token_limit")
            except ValueError:
                pass
        result.append(row)
    return result


def record_final_failure(context: str, issue_code: str) -> None:
    now = _now_text()
    with _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)",
            (_today_text(),),
        )
        conn.execute(
            """
            UPDATE ai_daily_usage
            SET final_failures = final_failures + 1,
                last_issue_context = ?,
                last_issue_code = ?,
                last_issue_at = ?
            WHERE usage_date = ?
            """,
            (str(context or "AI 설명"), str(issue_code), now, _today_text()),
        )


def record_replacement(context: str, issue_code: str) -> None:
    """AI 대신 계산 설명이나 고정 안내를 사용한 횟수를 남긴다."""
    now = _now_text()
    with _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)",
            (_today_text(),),
        )
        conn.execute(
            """
            UPDATE ai_daily_usage
            SET replacements = replacements + 1,
                last_issue_context = ?,
                last_issue_code = ?,
                last_issue_at = ?
            WHERE usage_date = ?
            """,
            (str(context or "AI 설명"), str(issue_code), now, _today_text()),
        )


def get_today_usage() -> dict:
    with _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)",
            (_today_text(),),
        )
        row = conn.execute(
            "SELECT * FROM ai_daily_usage WHERE usage_date = ?",
            (_today_text(),),
        ).fetchone()
        models = conn.execute(
            """
            SELECT provider, model, status, issue_code, checked_at
            FROM ai_model_health
            ORDER BY provider, model
            """
        ).fetchall()
        provider_limits = _provider_limit_rows(conn)
    result = dict(row) if row is not None else {"usage_date": _today_text()}
    result["models"] = [dict(model_row) for model_row in models]
    result["provider_limits"] = provider_limits
    result["next_reset_at"] = _next_reset_text()
    return result
