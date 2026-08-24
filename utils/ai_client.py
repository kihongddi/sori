# ai_client.py
# 설명문 생성용 AI 관리 — 무료 OpenRouter + 제한된 Groq fallback
#
# 우선순위: OPENROUTER_MODEL → OPENROUTER_FALLBACK_* 순서

import os
import logging
import time
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, time as datetime_time, timedelta, timezone
import requests
from openai import OpenAI
from utils.ai_output_guard import has_prompt_draft_artifacts
from utils import ai_usage_store
from config import OPENROUTER_API_KEY, GROQ_API_KEY

logger = logging.getLogger("sori.llm")


def _openrouter_window_date():
    """OpenRouter 일일 제한과 같은 UTC 날짜."""
    return datetime.now(timezone.utc).date()

# ─────────────────────────────────────────
# AI 클라이언트 초기화 (OpenRouter)
# ─────────────────────────────────────────

_openrouter_client = OpenAI(
    api_key=OPENROUTER_API_KEY,
    base_url="https://openrouter.ai/api/v1",
) if OPENROUTER_API_KEY else None

_groq_client = OpenAI(
    api_key=GROQ_API_KEY,
    base_url="https://api.groq.com/openai/v1",
) if GROQ_API_KEY else None

# ─────────────────────────────────────────
# Token Bucket — OpenRouter 일일 추적
# ─────────────────────────────────────────

OPENROUTER_DAILY_LIMIT = int(os.getenv("OPENROUTER_DAILY_LIMIT", "300000"))
OPENROUTER_WARN_THRESHOLD = int(OPENROUTER_DAILY_LIMIT * 0.8)

_token_count = 0
_token_date = _openrouter_window_date()
_provider_health: dict[str, dict[str, str | bool | None]] = {}
_last_success_provider = ""
_last_success_model = ""
_ai_cache: dict[str, dict[str, float | str]] = {}
_AI_CACHE_TTL_SEC = int(os.getenv("AI_CACHE_TTL_SEC", "600"))
_GROQ_MAX_INPUT_CHARS = int(os.getenv("GROQ_MAX_INPUT_CHARS", "12000"))
_GROQ_MAX_OUTPUT_TOKENS = int(os.getenv("GROQ_MAX_OUTPUT_TOKENS", "900"))
_groq_call_count = 0
_openrouter_key_status_cache: dict[str, float | int | bool] = {}
_OPENROUTER_KEY_STATUS_TTL_SEC = 600
_PERM_ERROR_HINTS = ("401", "403", "invalid_api_key", "authentication", "unauthorized", "forbidden")
_MODEL_SPECIAL_TOKEN_RE = re.compile(
    r"(?i)(?:"
    r"<\s*/?\s*(?:pad|unk|mask|eos|bos|cls|sep)\s*>"
    r"|&lt;\s*/?\s*(?:pad|unk|mask|eos|bos|cls|sep)\s*&gt;"
    r"|\[(?:PAD|UNK|MASK|EOS|BOS|CLS|SEP)\]"
    r"|<\|[^>|]{1,40}\|>"
    r")"
)
_cache_hits = 0
_cache_misses = 0


def _groq_model() -> str:
    configured = str(os.getenv("GROQ_MODEL", "openai/gpt-oss-20b") or "").strip()
    if configured == "llama-3.3-70b-versatile":
        # Groq에서 제거된 과거 기본값은 공식 지원 모델로 안전하게 최신화한다.
        return "openai/gpt-oss-20b"
    return configured or "openai/gpt-oss-20b"


@dataclass(frozen=True)
class AIResult:
    """AI 본문과 사용자에게 보여줄 수 있는 짧은 실패 분류."""

    text: str | None
    issue_codes: tuple[str, ...] = ()

    @property
    def issue_code(self) -> str:
        return self.issue_codes[0] if self.issue_codes else ""


_ISSUE_LABELS = {
    "format_error": "AI 응답 형식 오류",
    "empty_output": "AI가 빈 응답을 보냄",
    "model_unavailable": "설정된 무료 AI 모델 사용 불가",
    "rate_limit": "무료 AI 호출 제한",
    "auth_error": "AI 연결 인증 오류",
    "connection_error": "AI 연결 오류",
    "budget_limit": "SORI 내부 무료 사용 한도 도달",
    "not_configured": "무료 AI 연결 미설정",
    "provider_error": "AI 제공처 오류",
}


def issue_labels(issue_codes: tuple[str, ...] | list[str]) -> list[str]:
    """원문 예외 없이 사용자용 한국어 원인만 반환한다."""
    labels: list[str] = []
    for code in issue_codes:
        label = _ISSUE_LABELS.get(str(code), "AI 설명 생성 오류")
        if label not in labels:
            labels.append(label)
    return labels


def _safe_usage_call(func, *args, **kwargs):
    """사용량 기록 장애가 실제 추천·설명을 막지 않게 한다."""
    try:
        return func(*args, **kwargs)
    except Exception as exc:
        logger.warning("AI 사용량 기록 실패: %s", exc)
        return None


def _next_utc_midnight() -> datetime:
    now = datetime.now(timezone.utc)
    return datetime.combine(
        now.date() + timedelta(days=1),
        datetime_time.min,
        tzinfo=timezone.utc,
    )


def _refresh_openrouter_provider_limit(openrouter_attempts: int) -> None:
    """현재 키의 무료 등급을 확인하고 공식 UTC 일일 창을 기록한다.

    OpenRouter 공식 FAQ 기준 무료 모델은 기본 50회/일, 일정 크레딧 구매
    계정은 1,000회/일이다. 키 조회가 실패하면 보수적으로 50회를 사용한다.
    """
    now_mono = time.monotonic()
    cached_at = float(_openrouter_key_status_cache.get("checked_at", 0) or 0)
    request_limit = int(_openrouter_key_status_cache.get("request_limit", 50) or 50)
    if OPENROUTER_API_KEY and now_mono - cached_at >= _OPENROUTER_KEY_STATUS_TTL_SEC:
        try:
            response = requests.get(
                "https://openrouter.ai/api/v1/key",
                headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}"},
                timeout=6,
            )
            response.raise_for_status()
            data = (response.json() or {}).get("data") or {}
            request_limit = 50 if bool(data.get("is_free_tier", True)) else 1000
            _openrouter_key_status_cache.update(
                checked_at=now_mono,
                request_limit=request_limit,
                is_free_tier=bool(data.get("is_free_tier", True)),
            )
        except Exception as exc:
            logger.info("OpenRouter 키 등급 조회 생략: %s", _short_err(exc, 80))
            _openrouter_key_status_cache.update(
                checked_at=now_mono,
                request_limit=request_limit,
            )
    _safe_usage_call(
        ai_usage_store.update_provider_limits,
        "openrouter",
        request_limit=request_limit,
        request_remaining=max(0, request_limit - int(openrouter_attempts)),
        reset_requests_at=_next_utc_midnight().isoformat(timespec="seconds"),
    )


_DURATION_PART_RE = re.compile(r"(?P<value>\d+(?:\.\d+)?)(?P<unit>ms|d|h|m|s)")


def _duration_seconds(value: str) -> float | None:
    """Groq 헤더의 `2m59.56s`, `7.66s` 형식을 초로 바꾼다."""
    text_value = str(value or "").strip().lower()
    if not text_value:
        return None
    factors = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
    parts = list(_DURATION_PART_RE.finditer(text_value))
    if not parts:
        return None
    return sum(float(part.group("value")) * factors[part.group("unit")] for part in parts)


def _header_int(headers, name: str) -> int | None:
    try:
        raw = headers.get(name)
        return int(raw) if raw is not None and str(raw).strip() else None
    except (AttributeError, TypeError, ValueError):
        return None


def _record_groq_rate_headers(headers) -> None:
    """Groq가 매 응답에 제공하는 실제 남은 양과 움직이는 초기화 시각을 저장한다."""
    if not headers:
        return
    now = datetime.now(timezone.utc)
    request_reset_seconds = _duration_seconds(headers.get("x-ratelimit-reset-requests", ""))
    token_reset_seconds = _duration_seconds(headers.get("x-ratelimit-reset-tokens", ""))
    _safe_usage_call(
        ai_usage_store.update_provider_limits,
        "groq",
        request_limit=_header_int(headers, "x-ratelimit-limit-requests"),
        request_remaining=_header_int(headers, "x-ratelimit-remaining-requests"),
        token_limit=_header_int(headers, "x-ratelimit-limit-tokens"),
        token_remaining=_header_int(headers, "x-ratelimit-remaining-tokens"),
        reset_requests_at=(now + timedelta(seconds=request_reset_seconds)).isoformat(timespec="seconds")
        if request_reset_seconds is not None
        else "",
        reset_tokens_at=(now + timedelta(seconds=token_reset_seconds)).isoformat(timespec="seconds")
        if token_reset_seconds is not None
        else "",
    )


def _groq_request_available() -> bool:
    stored = _safe_usage_call(ai_usage_store.get_today_usage) or {}
    row = next(
        (
            item
            for item in (stored.get("provider_limits") or [])
            if item.get("provider") == "groq"
        ),
        {},
    )
    remaining = row.get("request_remaining")
    return remaining is None or int(remaining) > 0


def _classify_ai_error(error: Exception) -> str:
    message = str(error or "").lower()
    if "prompt_draft_output" in message or "model_artifact_output" in message:
        return "format_error"
    if "empty_output" in message:
        return "empty_output"
    if any(token in message for token in ("model_not_found", "does not exist", "unavailable", "404")):
        return "model_unavailable"
    if any(token in message for token in ("429", "rate limit", "quota", "503", "호출 한도")):
        return "rate_limit"
    if any(token in message for token in ("401", "403", "invalid_api_key", "authentication", "unauthorized", "forbidden")):
        return "auth_error"
    if any(token in message for token in ("timeout", "timed out", "connection", "network", "dns")):
        return "connection_error"
    return "provider_error"


def _model_status(issue_code: str) -> str:
    if issue_code in {"format_error", "empty_output"}:
        return "quality_error"
    if issue_code == "model_unavailable":
        return "unavailable"
    if issue_code == "rate_limit":
        return "rate_limited"
    if issue_code == "auth_error":
        return "auth_error"
    return "error"


def record_ai_replacement(context: str, issue_codes: tuple[str, ...] | list[str]) -> None:
    """호출부가 계산 설명으로 대체했음을 영구 통계에 남긴다."""
    code = str(next(iter(issue_codes), "provider_error"))
    _safe_usage_call(ai_usage_store.record_replacement, context, code)


def _now_str() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _short_err(e: Exception, max_len: int = 160) -> str:
    msg = str(e).replace("\n", " ").strip()
    return msg[:max_len] if len(msg) > max_len else msg


def _mark_ok(provider: str):
    row = _provider_health.setdefault(
        provider, {"ok": None, "last_error": "", "last_ok_at": "", "last_fail_at": ""}
    )
    row["ok"] = True
    row["last_error"] = ""
    row["last_ok_at"] = _now_str()


def _set_last_success(provider: str, model: str):
    global _last_success_provider, _last_success_model
    _last_success_provider = provider
    _last_success_model = model


def _mark_fail(provider: str, e: Exception):
    row = _provider_health.setdefault(
        provider, {"ok": None, "last_error": "", "last_ok_at": "", "last_fail_at": ""}
    )
    row["ok"] = False
    row["last_error"] = _short_err(e)
    row["last_fail_at"] = _now_str()


def _check_token_reset():
    """자정이 지나면 메모리 캐시만 비운다. 날짜별 통계는 DB가 구분한다."""
    global _token_count, _token_date, _cache_hits, _cache_misses
    if _openrouter_window_date() != _token_date:
        logger.info("OpenRouter Token Bucket 리셋 (어제 사용: %d토큰)", _token_count)
        _token_date = _openrouter_window_date()
        _ai_cache.clear()
        _cache_hits = 0
        _cache_misses = 0
    stored = _safe_usage_call(ai_usage_store.get_today_usage) or {}
    _token_count = int(stored.get("openrouter_tokens", 0) or 0)


def _add_tokens(n: int):
    """OpenRouter 사용 토큰 누적."""
    global _token_count
    _safe_usage_call(ai_usage_store.increment_counters, openrouter_tokens=max(0, int(n)))
    stored = _safe_usage_call(ai_usage_store.get_today_usage) or {}
    _token_count = int(stored.get("openrouter_tokens", _token_count + max(0, int(n))) or 0)
    if _token_count >= OPENROUTER_WARN_THRESHOLD:
        logger.warning(
            "OpenRouter 토큰 %d/%d 사용 (%.0f%%)",
            _token_count,
            OPENROUTER_DAILY_LIMIT,
            _token_count / OPENROUTER_DAILY_LIMIT * 100,
        )


def _has_budget(max_tokens: int) -> bool:
    """모든 SORI 프로세스가 함께 쓰는 내부 무료 사용 한도를 확인한다."""
    _check_token_reset()
    return _token_count + max_tokens <= OPENROUTER_DAILY_LIMIT


def _model_chain() -> list[str]:
    chain = [
        os.getenv("OPENROUTER_MODEL", "openrouter/free"),
        os.getenv("OPENROUTER_FALLBACK_1", ""),
        os.getenv("OPENROUTER_FALLBACK_2", ""),
        os.getenv("OPENROUTER_FALLBACK_3", ""),
        os.getenv("OPENROUTER_FALLBACK_4", ""),
    ]
    deduped = []
    for m in chain:
        model = str(m or "").strip()
        if not model:
            continue
        if model != "openrouter/free" and not model.endswith(":free"):
            logger.warning("무료 표시가 없는 OpenRouter 모델 제외: %s", model)
            continue
        if model not in deduped:
            deduped.append(model)
    return deduped


def _contains_model_artifacts(text: str) -> bool:
    body = str(text or "")
    if not body:
        return False
    if _MODEL_SPECIAL_TOKEN_RE.search(body):
        return True
    lowered = f" {body.lower()} "
    standalone_de = len(re.findall(r"(?<![a-z])de(?![a-z])", lowered))
    hangul_count = len(re.findall(r"[가-힣]", body))
    return hangul_count >= 8 and standalone_de >= 4


def _ai_output_quality_error(text: str) -> str:
    body = str(text or "").strip()
    if not body:
        return "empty_output"
    if _contains_model_artifacts(body):
        return "model_artifact_output"
    if has_prompt_draft_artifacts(body):
        return "prompt_draft_output"
    return ""


def _cache_key(system: str, user: str, max_tokens: int) -> str:
    raw = f"{system}\n---\n{user}\n---\n{max_tokens}\n---\n{','.join(_model_chain())}\n---\n{_groq_model()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> str | None:
    global _cache_hits, _cache_misses
    row = _ai_cache.get(key)
    if not row:
        _cache_misses += 1
        _safe_usage_call(ai_usage_store.increment_counters, cache_misses=1)
        return None
    expires_at = float(row.get("expires_at", 0))
    if time.time() > expires_at:
        _ai_cache.pop(key, None)
        _cache_misses += 1
        _safe_usage_call(ai_usage_store.increment_counters, cache_misses=1)
        return None
    _cache_hits += 1
    _safe_usage_call(ai_usage_store.increment_counters, cache_hits=1)
    return str(row.get("value", ""))


def _cache_set(key: str, value: str):
    if not value:
        return
    _ai_cache[key] = {"value": value, "expires_at": time.time() + _AI_CACHE_TTL_SEC}


def _is_permanent_error(e: Exception) -> bool:
    msg = str(e).lower()
    return any(hint in msg for hint in _PERM_ERROR_HINTS)


def get_token_usage() -> dict:
    """재시작·별도 실행을 합친 현재 제공처별 사용 창 현황."""
    _check_token_reset()
    stored = _safe_usage_call(ai_usage_store.get_today_usage) or {}
    initial_provider_limits = {
        str(row.get("provider") or ""): row
        for row in (stored.get("provider_limits") or [])
        if isinstance(row, dict)
    }
    openrouter_window_attempts = int(
        (initial_provider_limits.get("openrouter") or {}).get("attempts", 0) or 0
    )
    _refresh_openrouter_provider_limit(openrouter_window_attempts)
    stored = _safe_usage_call(ai_usage_store.get_today_usage) or stored
    provider_limits = {
        str(row.get("provider") or ""): row
        for row in (stored.get("provider_limits") or [])
        if isinstance(row, dict)
    }
    openrouter_provider = provider_limits.get("openrouter") or {}
    groq_provider = provider_limits.get("groq") or {}
    models = _model_chain()
    primary_model = models[0] if models else "무료 모델 없음"
    fallback_models = []
    for idx, model in enumerate(models[1:], start=1):
        key = f"openrouter_fb_{idx}"
        fallback_models.append(
            {
                "name": f"Fallback {idx}",
                "model": model,
                "health_key": key,
                "status": "활성" if _openrouter_client else "미설정",
            }
        )
    persistent_hits = int(stored.get("cache_hits", 0) or 0)
    persistent_misses = int(stored.get("cache_misses", 0) or 0)
    total_cache = persistent_hits + persistent_misses
    openrouter_used = int(stored.get("openrouter_tokens", _token_count) or 0)
    limit = max(1, OPENROUTER_DAILY_LIMIT)
    return {
        "primary_provider": "openrouter",
        "primary_status": "OpenRouter 활성 (Primary)" if _openrouter_client else "미설정",
        "primary_model": primary_model,
        "secondary_provider": "groq",
        "secondary_status": "Groq 활성 (External Fallback)" if _groq_client else "미설정",
        "secondary_model": _groq_model(),
        "groq_calls": int(groq_provider.get("attempts", _groq_call_count) or 0),
        "groq_call_limit": int(groq_provider.get("request_limit") or 0),
        "groq_request_remaining": groq_provider.get("request_remaining"),
        "groq_token_limit": groq_provider.get("token_limit"),
        "groq_token_remaining": groq_provider.get("token_remaining"),
        "groq_reset_requests_at": groq_provider.get("reset_requests_at", ""),
        "groq_reset_tokens_at": groq_provider.get("reset_tokens_at", ""),
        "fallback_models": fallback_models,
        "health": _provider_health,
        "last_success_provider": stored.get("last_success_provider") or _last_success_provider,
        "last_success_model": stored.get("last_success_model") or _last_success_model,
        "last_success_at": stored.get("last_success_at", ""),
        "last_issue_context": stored.get("last_issue_context", ""),
        "last_issue_code": stored.get("last_issue_code", ""),
        "last_issue_at": stored.get("last_issue_at", ""),
        "next_reset_at": stored.get("next_reset_at", "매일 09:00 KST"),
        "openrouter_request_limit": int(openrouter_provider.get("request_limit") or 50),
        "openrouter_request_remaining": int(openrouter_provider.get("request_remaining") or 0),
        "openrouter_used": openrouter_used,
        "openrouter_limit": limit,
        "openrouter_remaining": max(0, limit - openrouter_used),
        "openrouter_pct": round(openrouter_used / limit * 100, 1),
        "ai_cache_ttl_sec": _AI_CACHE_TTL_SEC,
        "ai_cache_size": len(_ai_cache),
        "ai_cache_hits": persistent_hits,
        "ai_cache_misses": persistent_misses,
        "ai_cache_hit_rate": round((persistent_hits / total_cache) * 100, 1) if total_cache else 0.0,
        "requests": int(stored.get("requests", 0) or 0),
        "successes": int(stored.get("successes", 0) or 0),
        "final_failures": int(stored.get("final_failures", 0) or 0),
        "replacements": int(stored.get("replacements", 0) or 0),
        "quality_blocked": int(stored.get("quality_blocked", 0) or 0),
        "openrouter_attempts": int(openrouter_provider.get("attempts", 0) or 0),
        "openrouter_successes": int(openrouter_provider.get("successes", 0) or 0),
        "openrouter_failures": int(openrouter_provider.get("failures", 0) or 0),
        "groq_attempts": int(groq_provider.get("attempts", 0) or 0),
        "groq_successes": int(groq_provider.get("successes", 0) or 0),
        "groq_failures": int(groq_provider.get("failures", 0) or 0),
        "models": list(stored.get("models") or []),
        "paid_models_blocked": True,
        "estimated_cost_won": 0,
    }


# ─────────────────────────────────────────
# AI 호출
# ─────────────────────────────────────────


def _call_openrouter_model(model: str, system: str, user: str, max_tokens: int = 400) -> str:
    resp = _openrouter_client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0.1,
    )
    msg = resp.choices[0].message
    usage = getattr(resp, "usage", None)
    if usage and getattr(usage, "total_tokens", None):
        _add_tokens(int(usage.total_tokens))
    else:
        _add_tokens(max_tokens)
    if msg.content:
        return msg.content.strip()
    return ""


def _call_groq(system: str, user: str, max_tokens: int = 400) -> str:
    global _groq_call_count
    if not _groq_client:
        raise RuntimeError("GROQ_API_KEY 미설정")
    if len(system) + len(user) > _GROQ_MAX_INPUT_CHARS:
        raise RuntimeError("Groq 입력 크기 제한 초과")
    if max_tokens > _GROQ_MAX_OUTPUT_TOKENS:
        raise RuntimeError("Groq 출력 크기 제한 초과")
    _groq_call_count += 1
    _safe_usage_call(ai_usage_store.increment_counters, groq_attempts=1)
    _safe_usage_call(ai_usage_store.increment_provider_counters, "groq", attempts=1)
    create_args = {
        "model": _groq_model(),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.1,
    }
    raw_client = getattr(_groq_client.chat.completions, "with_raw_response", None)
    raw_create = getattr(raw_client, "create", None)
    if callable(raw_create):
        raw_response = raw_create(**create_args)
        _record_groq_rate_headers(getattr(raw_response, "headers", None))
        resp = raw_response.parse()
    else:
        resp = _groq_client.chat.completions.create(**create_args)
    msg = resp.choices[0].message
    if msg.content:
        return msg.content.strip()
    return ""


def _ordered_issue_codes(codes: list[str]) -> tuple[str, ...]:
    order = (
        "format_error",
        "empty_output",
        "model_unavailable",
        "rate_limit",
        "auth_error",
        "connection_error",
        "budget_limit",
        "not_configured",
        "provider_error",
    )
    return tuple(code for code in order if code in codes)


def _call_ai_result(
    system: str,
    user: str,
    max_tokens: int = 400,
    alert_on_fail: bool = True,
    context_label: str = "AI 설명",
) -> AIResult:
    """
    OpenRouter 모델 체인 fallback.
    1. OPENROUTER_MODEL(primary)
    2. OPENROUTER_FALLBACK_1~
    3. 모두 실패 시 None
    """
    _safe_usage_call(ai_usage_store.increment_counters, requests=1)
    issue_codes: list[str] = []
    cache_key = _cache_key(system, user, max_tokens)
    cached = _cache_get(cache_key)
    if cached:
        quality_error = _ai_output_quality_error(cached)
        if not quality_error:
            _safe_usage_call(ai_usage_store.increment_counters, successes=1)
            return AIResult(cached)
        _ai_cache.pop(cache_key, None)
        code = "empty_output" if quality_error == "empty_output" else "format_error"
        issue_codes.append(code)
        _safe_usage_call(ai_usage_store.increment_counters, quality_blocked=1)
        logger.warning("AI 캐시 출력 품질 미달로 폐기: %s", quality_error)

    if _openrouter_client and _has_budget(max_tokens):
        models = _model_chain()
        for idx, model in enumerate(models):
            key = "openrouter_primary" if idx == 0 else f"openrouter_fb_{idx}"
            for attempt in range(3):
                try:
                    _safe_usage_call(ai_usage_store.increment_counters, openrouter_attempts=1)
                    _safe_usage_call(
                        ai_usage_store.increment_provider_counters,
                        "openrouter",
                        attempts=1,
                    )
                    out = _call_openrouter_model(model, system, user, max_tokens)
                    quality_error = _ai_output_quality_error(out)
                    if not quality_error:
                        _mark_ok(key)
                        _set_last_success("openrouter", model)
                        _safe_usage_call(
                            ai_usage_store.increment_counters,
                            openrouter_successes=1,
                        )
                        _safe_usage_call(
                            ai_usage_store.increment_provider_counters,
                            "openrouter",
                            successes=1,
                        )
                        _safe_usage_call(ai_usage_store.record_model_status, "openrouter", model, "ok", "")
                        _safe_usage_call(ai_usage_store.record_success, "openrouter", model)
                        _cache_set(cache_key, out)
                        logger.info("OpenRouter 성공: %s", model)
                        return AIResult(out)
                    raise ValueError(f"AI 출력 품질 미달: {quality_error}")
                except Exception as e:
                    _mark_fail(key, e)
                    code = _classify_ai_error(e)
                    issue_codes.append(code)
                    increments = {"openrouter_failures": 1}
                    if code in {"format_error", "empty_output"}:
                        increments["quality_blocked"] = 1
                    _safe_usage_call(ai_usage_store.increment_counters, **increments)
                    _safe_usage_call(
                        ai_usage_store.increment_provider_counters,
                        "openrouter",
                        failures=1,
                    )
                    _safe_usage_call(
                        ai_usage_store.record_model_status,
                        "openrouter",
                        model,
                        _model_status(code),
                        code,
                    )
                    if _is_permanent_error(e):
                        logger.warning("OpenRouter 영구 오류 감지 (%s): %s", model, e)
                        break
                    err = str(e).lower()
                    if ("429" in str(e) or "rate" in err or "quota" in err or "503" in str(e)) and attempt < 2:
                        time.sleep(0.8 * (attempt + 1))
                        continue
                    logger.warning("OpenRouter 모델 실패 (%s) → 다음 fallback: %s", model, e)
                    break
    elif _openrouter_client:
        issue_codes.append("budget_limit")
        logger.warning("OpenRouter 예산 한도 도달 (%d/%d) → Groq fallback 시도", _token_count, OPENROUTER_DAILY_LIMIT)
    else:
        issue_codes.append("not_configured")
        logger.warning("OPENROUTER_API_KEY 미설정 → Groq fallback 시도")

    for attempt in range(3):
        try:
            if not _groq_request_available():
                raise RuntimeError("Groq 제공처 호출 한도 도달")
            out = _call_groq(system, user, max_tokens)
            quality_error = _ai_output_quality_error(out)
            if not quality_error:
                model = _groq_model()
                _mark_ok("groq_external")
                _set_last_success("groq", model)
                _safe_usage_call(ai_usage_store.increment_counters, groq_successes=1)
                _safe_usage_call(
                    ai_usage_store.increment_provider_counters,
                    "groq",
                    successes=1,
                )
                _safe_usage_call(ai_usage_store.record_model_status, "groq", model, "ok", "")
                _safe_usage_call(ai_usage_store.record_success, "groq", model)
                _cache_set(cache_key, out)
                logger.info("Groq fallback 성공")
                return AIResult(out)
            raise ValueError(f"AI 출력 품질 미달: {quality_error}")
        except Exception as e:
            response_headers = getattr(getattr(e, "response", None), "headers", None)
            _record_groq_rate_headers(response_headers)
            _mark_fail("groq_external", e)
            code = _classify_ai_error(e)
            issue_codes.append(code)
            # 로컬에서 남은 요청 0을 확인한 경우는 외부 실패 횟수로 세지 않는다.
            if "제공처 호출 한도" not in str(e):
                increments = {"groq_failures": 1}
                if code in {"format_error", "empty_output"}:
                    increments["quality_blocked"] = 1
                _safe_usage_call(ai_usage_store.increment_counters, **increments)
                _safe_usage_call(
                    ai_usage_store.increment_provider_counters,
                    "groq",
                    failures=1,
                )
                _safe_usage_call(
                    ai_usage_store.record_model_status,
                    "groq",
                    _groq_model(),
                    _model_status(code),
                    code,
                )
            if _is_permanent_error(e):
                logger.warning("Groq 영구 오류 감지: %s", e)
                break
            err = str(e).lower()
            if ("429" in str(e) or "rate" in err or "quota" in err or "503" in str(e)) and attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            logger.warning("Groq fallback 실패: %s", e)
            break

    final_codes = _ordered_issue_codes(issue_codes or ["provider_error"])
    _safe_usage_call(
        ai_usage_store.record_final_failure,
        context_label,
        final_codes[0] if final_codes else "provider_error",
    )
    if alert_on_fail:
        logger.error(
            "AI 모델 체인 전체 실패 — %s의 한국어 대체 경로로 전환 (%s)",
            context_label,
            ",".join(final_codes),
        )
    return AIResult(None, final_codes)


def call_ai_with_status(
    system: str,
    user: str,
    max_tokens: int = 1500,
    alert_on_fail: bool = True,
    context_label: str = "AI 설명",
) -> AIResult:
    """본문과 안전한 실패 분류를 함께 반환한다."""
    return _call_ai_result(
        system,
        user,
        max_tokens,
        alert_on_fail=alert_on_fail,
        context_label=context_label,
    )


def call_ai(
    system: str,
    user: str,
    max_tokens: int = 1500,
    alert_on_fail: bool = True,
    context_label: str = "AI 설명",
) -> str | None:
    """설명문 생성용 무료 우선 AI 호출."""
    return call_ai_with_status(
        system,
        user,
        max_tokens,
        alert_on_fail=alert_on_fail,
        context_label=context_label,
    ).text
