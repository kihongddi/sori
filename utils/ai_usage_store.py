"""현재 무료 AI 사용 창에 필요한 숫자만 SQLite에 보관한다.

프롬프트, 응답 본문, API 키와 원문 오류는 저장하지 않는다.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "ai_usage.db"
_KST = ZoneInfo("Asia/Seoul")
_DB_LOCK = threading.RLock()
_SCHEMA_PATH: Path | None = None
_ISSUE_COUNTERS = {"final_failures", "replacements"}


def _utc_now(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _now_text(now: datetime | None = None) -> str:
    return _utc_now(now).isoformat(timespec="seconds")


def _today_text(now: datetime | None = None) -> str:
    return _utc_now(now).date().isoformat()


def _next_openrouter_reset(now: datetime | None = None) -> datetime:
    now_utc = _utc_now(now)
    return datetime.combine(
        now_utc.date() + timedelta(days=1),
        time.min,
        tzinfo=timezone.utc,
    )


def next_openrouter_reset_at(now: datetime | None = None) -> str:
    """OpenRouter의 다음 UTC 일일 초기화 시각을 저장 형식으로 반환한다."""
    return _next_openrouter_reset(now).isoformat(timespec="seconds")


def _next_reset_text(now: datetime | None = None) -> str:
    return _next_openrouter_reset(now).astimezone(_KST).strftime("%Y-%m-%d %H:%M KST")


def _create_schema(conn: sqlite3.Connection) -> None:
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
            last_success_provider TEXT NOT NULL DEFAULT '',
            last_success_model TEXT NOT NULL DEFAULT '',
            last_success_at TEXT NOT NULL DEFAULT '',
            last_issue_context TEXT NOT NULL DEFAULT '',
            last_issue_code TEXT NOT NULL DEFAULT ''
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
            reset_requests_at TEXT NOT NULL DEFAULT '',
            reset_tokens_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.commit()


def _connect() -> sqlite3.Connection:
    """연결은 매번 열되 표 생성은 DB 경로별 최초 한 번만 수행한다."""
    global _SCHEMA_PATH
    db_path = _DB_PATH.resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    existed = db_path.exists()
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    if not existed or _SCHEMA_PATH != db_path:
        _create_schema(conn)
        _SCHEMA_PATH = db_path
    return conn


def _parse_utc(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ensure_provider(conn: sqlite3.Connection, provider: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO ai_provider_limits (provider) VALUES (?)",
        (str(provider),),
    )


def _maintain_current_windows(conn: sqlite3.Connection, now: datetime | None = None) -> None:
    """현재 날짜 한 줄만 남기고 만료된 제공처 창을 한곳에서 초기화한다."""
    now_utc = _utc_now(now)
    today = now_utc.date().isoformat()
    conn.execute("DELETE FROM ai_daily_usage WHERE usage_date <> ?", (today,))
    conn.execute("INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)", (today,))

    for raw in conn.execute(
        "SELECT provider, reset_requests_at, reset_tokens_at FROM ai_provider_limits"
    ).fetchall():
        provider = str(raw["provider"])
        request_reset = _parse_utc(raw["reset_requests_at"])
        token_reset = _parse_utc(raw["reset_tokens_at"])
        if request_reset is not None and request_reset <= now_utc:
            conn.execute(
                """
                UPDATE ai_provider_limits
                SET request_remaining = request_limit,
                    attempts = 0,
                    successes = 0,
                    reset_requests_at = ''
                WHERE provider = ?
                """,
                (provider,),
            )
        if token_reset is not None and token_reset <= now_utc:
            conn.execute(
                """
                UPDATE ai_provider_limits
                SET token_remaining = token_limit,
                    reset_tokens_at = ''
                WHERE provider = ?
                """,
                (provider,),
            )


def _sync_openrouter_window(
    conn: sqlite3.Connection,
    request_limit: int | None,
    now: datetime | None = None,
) -> None:
    _ensure_provider(conn, "openrouter")
    row = conn.execute(
        "SELECT request_limit, attempts, reset_requests_at FROM ai_provider_limits WHERE provider = 'openrouter'"
    ).fetchone()
    limit = max(1, int(request_limit or (row["request_limit"] if row else 0) or 50))
    attempts = max(0, int(row["attempts"] if row else 0))
    reset_at = str(row["reset_requests_at"] if row else "") or next_openrouter_reset_at(now)
    conn.execute(
        """
        UPDATE ai_provider_limits
        SET request_limit = ?, request_remaining = ?, reset_requests_at = ?
        WHERE provider = 'openrouter'
        """,
        (limit, max(0, limit - attempts), reset_at),
    )


def _apply_provider_limits(
    conn: sqlite3.Connection,
    provider: str,
    values: dict[str, object] | None,
) -> None:
    _ensure_provider(conn, provider)
    allowed = {
        "request_limit",
        "request_remaining",
        "token_limit",
        "token_remaining",
        "reset_requests_at",
        "reset_tokens_at",
    }
    clean = {key: value for key, value in (values or {}).items() if key in allowed and value is not None}
    if not clean:
        return
    assignments = ", ".join(f"{key} = ?" for key in clean)
    conn.execute(
        f"UPDATE ai_provider_limits SET {assignments} WHERE provider = ?",
        (*clean.values(), str(provider)),
    )


def _snapshot(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    row = conn.execute(
        "SELECT * FROM ai_daily_usage WHERE usage_date = ?",
        (_today_text(now),),
    ).fetchone()
    providers = conn.execute(
        "SELECT * FROM ai_provider_limits ORDER BY provider"
    ).fetchall()
    result = dict(row) if row is not None else {"usage_date": _today_text(now)}
    result["provider_limits"] = [dict(provider) for provider in providers]
    result["next_reset_at"] = _next_reset_text(now)
    return result


def record_request(
    *,
    cached_success: bool = False,
    quality_blocked: bool = False,
    openrouter_request_limit: int | None = None,
    now: datetime | None = None,
) -> dict:
    """사용자 요청을 기록하고 같은 연결에서 현재 사용 창을 반환한다."""
    with _DB_LOCK, _connect() as conn:
        _maintain_current_windows(conn, now)
        _sync_openrouter_window(conn, openrouter_request_limit, now)
        conn.execute(
            """
            UPDATE ai_daily_usage
            SET requests = requests + 1,
                successes = successes + ?,
                quality_blocked = quality_blocked + ?
            WHERE usage_date = ?
            """,
            (int(cached_success), int(quality_blocked), _today_text(now)),
        )
        return _snapshot(conn, now)


def update_provider_limits(
    provider: str,
    *,
    request_limit: int | None = None,
    request_remaining: int | None = None,
    token_limit: int | None = None,
    token_remaining: int | None = None,
    reset_requests_at: str | None = None,
    reset_tokens_at: str | None = None,
) -> dict:
    """제공처가 알려준 값만 갱신하고 전달되지 않은 기존 값은 보존한다."""
    values = {
        "request_limit": request_limit,
        "request_remaining": request_remaining,
        "token_limit": token_limit,
        "token_remaining": token_remaining,
        "reset_requests_at": reset_requests_at,
        "reset_tokens_at": reset_tokens_at,
    }
    with _DB_LOCK, _connect() as conn:
        _apply_provider_limits(conn, provider, values)
        row = conn.execute(
            "SELECT * FROM ai_provider_limits WHERE provider = ?",
            (str(provider),),
        ).fetchone()
        return dict(row) if row is not None else {"provider": str(provider)}


def record_provider_result(
    provider: str,
    model: str,
    *,
    success: bool,
    quality_blocked: bool = False,
    tokens: int = 0,
    limits: dict[str, object] | None = None,
    now: datetime | None = None,
) -> int:
    """외부 AI 시도와 결과를 한 번에 기록하고 OpenRouter 누적 토큰을 반환한다."""
    provider_name = str(provider)
    token_delta = max(0, int(tokens)) if provider_name == "openrouter" else 0
    with _DB_LOCK, _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)",
            (_today_text(now),),
        )
        _apply_provider_limits(conn, provider_name, limits)
        supplied_remaining = limits is not None and limits.get("request_remaining") is not None
        if not supplied_remaining:
            conn.execute(
                """
                UPDATE ai_provider_limits
                SET request_remaining = CASE
                    WHEN request_remaining IS NULL THEN NULL
                    ELSE MAX(0, request_remaining - 1)
                END
                WHERE provider = ?
                """,
                (provider_name,),
            )
        conn.execute(
            """
            UPDATE ai_provider_limits
            SET attempts = attempts + 1,
                successes = successes + ?
            WHERE provider = ?
            """,
            (int(success), provider_name),
        )
        if success:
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
                (
                    token_delta,
                    provider_name,
                    str(model),
                    _now_text(now),
                    _today_text(now),
                ),
            )
        else:
            conn.execute(
                """
                UPDATE ai_daily_usage
                SET quality_blocked = quality_blocked + ?,
                    openrouter_tokens = openrouter_tokens + ?
                WHERE usage_date = ?
                """,
                (int(quality_blocked), token_delta, _today_text(now)),
            )
        row = conn.execute(
            "SELECT openrouter_tokens FROM ai_daily_usage WHERE usage_date = ?",
            (_today_text(now),),
        ).fetchone()
        return int(row[0] if row is not None else 0)


def _record_issue(counter: str, context: str, issue_code: str) -> None:
    if counter not in _ISSUE_COUNTERS:
        return
    with _DB_LOCK, _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO ai_daily_usage (usage_date) VALUES (?)",
            (_today_text(),),
        )
        conn.execute(
            f"""
            UPDATE ai_daily_usage
            SET {counter} = {counter} + 1,
                last_issue_context = ?,
                last_issue_code = ?
            WHERE usage_date = ?
            """,
            (str(context or "AI 설명"), str(issue_code), _today_text()),
        )


def record_final_failure(context: str, issue_code: str) -> None:
    _record_issue("final_failures", context, issue_code)


def record_replacement(context: str, issue_code: str) -> None:
    _record_issue("replacements", context, issue_code)


def get_today_usage(
    *,
    openrouter_request_limit: int | None = None,
    now: datetime | None = None,
) -> dict:
    """현재 OpenRouter·Groq 사용 창과 오늘 결과를 반환한다."""
    with _DB_LOCK, _connect() as conn:
        _maintain_current_windows(conn, now)
        _sync_openrouter_window(conn, openrouter_request_limit, now)
        return _snapshot(conn, now)
