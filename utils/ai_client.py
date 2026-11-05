# ai_client.py
# 설명문 생성용 AI 관리 — 무료 OpenRouter + 제한된 Groq fallback
#
# 우선순위: OPENROUTER_MODEL → OPENROUTER_FALLBACK_* 순서

import os
import logging
import time
import hashlib
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import requests
from openai import OpenAI
from utils.ai_output_guard import ai_output_quality_error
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

_cache_date = _openrouter_window_date()
_ai_cache: dict[str, dict[str, float | str]] = {}
_AI_CACHE_TTL_SEC = int(os.getenv("AI_CACHE_TTL_SEC", "600"))
_GROQ_MAX_INPUT_CHARS = int(os.getenv("GROQ_MAX_INPUT_CHARS", "12000"))
_GROQ_MAX_OUTPUT_TOKENS = int(os.getenv("GROQ_MAX_OUTPUT_TOKENS", "900"))
_openrouter_key_status_cache: dict[str, float | int | bool] = {}
_OPENROUTER_KEY_STATUS_TTL_SEC = 600
_PERM_ERROR_HINTS = ("401", "403", "invalid_api_key", "authentication", "unauthorized", "forbidden")
_usage_state_lock = threading.Lock()
_usage_tracking_available = True
_usage_tracking_alerted = False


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
    """장부 작업을 한 번 재시도하되, 실패해도 추천·설명은 계속한다."""
    global _usage_tracking_available, _usage_tracking_alerted

    last_error: Exception | None = None
    for attempt in range(2):
        try:
            result = func(*args, **kwargs)
            with _usage_state_lock:
                recovered = not _usage_tracking_available
                _usage_tracking_available = True
                _usage_tracking_alerted = False
            if recovered:
                logger.info("AI 사용량 장부 연결 복구")
            return result
        except Exception as exc:
            last_error = exc
            if attempt == 0:
                time.sleep(0.1)

    with _usage_state_lock:
        _usage_tracking_available = False
        should_alert = not _usage_tracking_alerted
        _usage_tracking_alerted = True
    logger.warning("AI 사용량 장부 작업 2회 실패: %s", last_error)
    if should_alert:
        try:
            from telegram_bot.sender import record_recommendation_issue, send_message

            if record_recommendation_issue("AI 사용량 장부", "사용량 기록 실패", handling="추천은 계속 진행, 사용량 숫자는 일부 누락 가능"):
                return None

            send_message(
                "⚠️ <b>[AI 사용량 기록 오류]</b>\n"
                "사용량 장부 연결을 두 번 시도했지만 실패했습니다.\n"
                "추천과 AI 설명은 계속 진행하며, /token 숫자는 일부 빠질 수 있습니다.\n"
                "다음 AI 작업에서 자동으로 다시 연결합니다."
            )
        except Exception as alert_error:
            logger.warning("AI 사용량 기록 오류 DM 전송 실패: %s", alert_error)
    return None


def _openrouter_free_request_limit() -> int:
    """현재 키의 무료 등급을 확인하고 공식 일일 요청 한도를 반환한다.

    OpenRouter 공식 FAQ 기준 무료 모델은 기본 50회/일, 일정 크레딧 구매
    계정은 1,000회/일이다. 키 조회가 실패하면 보수적으로 50회를 사용한다.
    """
    now_mono = time.monotonic()
    cached_at = float(_openrouter_key_status_cache.get("checked_at", 0) or 0)
    request_limit = int(_openrouter_key_status_cache.get("request_limit", 50) or 50)
    if OPENROUTER_API_KEY and (
        not _openrouter_key_status_cache or now_mono - cached_at >= _OPENROUTER_KEY_STATUS_TTL_SEC
    ):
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
    return request_limit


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


def _groq_rate_limits(headers) -> dict[str, object]:
    """Groq 응답 헤더에서 제공된 한도 값만 추출한다."""
    if not headers:
        return {}
    now = datetime.now(timezone.utc)
    request_reset_seconds = _duration_seconds(headers.get("x-ratelimit-reset-requests", ""))
    token_reset_seconds = _duration_seconds(headers.get("x-ratelimit-reset-tokens", ""))
    values = {
        "request_limit": _header_int(headers, "x-ratelimit-limit-requests"),
        "request_remaining": _header_int(headers, "x-ratelimit-remaining-requests"),
        "token_limit": _header_int(headers, "x-ratelimit-limit-tokens"),
        "token_remaining": _header_int(headers, "x-ratelimit-remaining-tokens"),
        "reset_requests_at": (
            (now + timedelta(seconds=request_reset_seconds)).isoformat(timespec="seconds")
            if request_reset_seconds is not None
            else None
        ),
        "reset_tokens_at": (
            (now + timedelta(seconds=token_reset_seconds)).isoformat(timespec="seconds")
            if token_reset_seconds is not None
            else None
        ),
    }
    return {key: value for key, value in values.items() if value is not None}


def _provider_row(stored: dict, provider: str) -> dict:
    return next(
        (
            item
            for item in (stored.get("provider_limits") or [])
            if item.get("provider") == provider
        ),
        {},
    )


def _groq_limit_reason(stored: dict) -> str:
    row = _provider_row(stored, "groq")
    request_remaining = row.get("request_remaining")
    token_remaining = row.get("token_remaining")
    if request_remaining is not None and int(request_remaining) <= 0:
        return "request_limit"
    if token_remaining is not None and int(token_remaining) <= 0:
        return "token_limit"
    return ""


def _classify_ai_error(error: Exception) -> str:
    message = str(error or "").lower()
    if any(
        code in message
        for code in (
            "encoding_corrupted_output",
            "prompt_draft_output",
            "model_artifact_output",
        )
    ):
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


def record_ai_replacement(context: str, issue_codes: tuple[str, ...] | list[str]) -> None:
    """호출부가 계산 설명으로 대체했음을 영구 통계에 남긴다."""
    code = str(next(iter(issue_codes), "provider_error"))
    _safe_usage_call(ai_usage_store.record_replacement, context, code)


def _short_err(e: Exception, max_len: int = 160) -> str:
    msg = str(e).replace("\n", " ").strip()
    return msg[:max_len] if len(msg) > max_len else msg


def _check_cache_reset() -> None:
    """OpenRouter의 UTC 날짜가 바뀌면 메모리 답변 캐시만 비운다."""
    global _cache_date
    current_date = _openrouter_window_date()
    if current_date != _cache_date:
        _cache_date = current_date
        _ai_cache.clear()


def _has_budget(stored: dict, max_tokens: int) -> bool:
    """현재 저장값으로 SORI 내부 무료 토큰 보호 한도를 확인한다."""
    used = int(stored.get("openrouter_tokens", 0) or 0)
    return used + max_tokens <= OPENROUTER_DAILY_LIMIT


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


def _cache_key(system: str, user: str, max_tokens: int) -> str:
    raw = f"{system}\n---\n{user}\n---\n{max_tokens}\n---\n{','.join(_model_chain())}\n---\n{_groq_model()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> str | None:
    row = _ai_cache.get(key)
    if not row:
        return None
    expires_at = float(row.get("expires_at", 0))
    if time.time() > expires_at:
        _ai_cache.pop(key, None)
        return None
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
    _check_cache_reset()
    request_limit = _openrouter_free_request_limit()
    stored = _safe_usage_call(
        ai_usage_store.get_today_usage,
        openrouter_request_limit=request_limit,
    ) or {}
    provider_limits = {
        str(row.get("provider") or ""): row
        for row in (stored.get("provider_limits") or [])
        if isinstance(row, dict)
    }
    openrouter_provider = provider_limits.get("openrouter") or {}
    groq_provider = provider_limits.get("groq") or {}
    models = _model_chain()
    primary_model = models[0] if models else "무료 모델 없음"
    return {
        "tracking_available": _usage_tracking_available,
        "primary_provider": "openrouter",
        "primary_model": primary_model,
        "last_success_model": stored.get("last_success_model", ""),
        "groq_call_limit": int(groq_provider.get("request_limit") or 0),
        "groq_request_remaining": groq_provider.get("request_remaining"),
        "groq_reset_requests_at": groq_provider.get("reset_requests_at", ""),
        "groq_token_limit": groq_provider.get("token_limit"),
        "groq_token_remaining": groq_provider.get("token_remaining"),
        "groq_reset_tokens_at": groq_provider.get("reset_tokens_at", ""),
        "last_success_provider": stored.get("last_success_provider", ""),
        "last_success_at": stored.get("last_success_at", ""),
        "last_issue_context": stored.get("last_issue_context", ""),
        "last_issue_code": stored.get("last_issue_code", ""),
        "next_reset_at": stored.get("next_reset_at", "매일 09:00 KST"),
        "openrouter_request_limit": int(openrouter_provider.get("request_limit") or 50),
        "openrouter_request_remaining": int(openrouter_provider.get("request_remaining") or 0),
        "requests": int(stored.get("requests", 0) or 0),
        "successes": int(stored.get("successes", 0) or 0),
        "final_failures": int(stored.get("final_failures", 0) or 0),
        "replacements": int(stored.get("replacements", 0) or 0),
        "quality_blocked": int(stored.get("quality_blocked", 0) or 0),
        "openrouter_tokens": int(stored.get("openrouter_tokens", 0) or 0),
        "openrouter_token_limit": OPENROUTER_DAILY_LIMIT,
        "openrouter_attempts": int(openrouter_provider.get("attempts", 0) or 0),
        "openrouter_successes": int(openrouter_provider.get("successes", 0) or 0),
        "groq_attempts": int(groq_provider.get("attempts", 0) or 0),
        "groq_successes": int(groq_provider.get("successes", 0) or 0),
    }


# ─────────────────────────────────────────
# AI 호출
# ─────────────────────────────────────────


def _call_openrouter_model(
    model: str,
    system: str,
    user: str,
    max_tokens: int = 400,
) -> tuple[str, int]:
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
    used_tokens = int(usage.total_tokens) if usage and getattr(usage, "total_tokens", None) else max_tokens
    return (msg.content.strip() if msg.content else "", used_tokens)


def _call_groq(system: str, user: str, max_tokens: int = 400) -> tuple[str, dict[str, object]]:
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
        limits = _groq_rate_limits(getattr(raw_response, "headers", None))
        resp = raw_response.parse()
    else:
        limits = {}
        resp = _groq_client.chat.completions.create(**create_args)
    msg = resp.choices[0].message
    if msg.content:
        return msg.content.strip(), limits
    return "", limits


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
    _check_cache_reset()
    issue_codes: list[str] = []
    cache_key = _cache_key(system, user, max_tokens)
    cached = _cache_get(cache_key)
    if cached:
        quality_error = ai_output_quality_error(cached)
        if not quality_error:
            _safe_usage_call(
                ai_usage_store.record_request,
                cached_success=True,
            )
            return AIResult(cached)
        _ai_cache.pop(cache_key, None)
        code = "empty_output" if quality_error == "empty_output" else "format_error"
        issue_codes.append(code)
        logger.warning("AI 캐시 출력 품질 미달로 폐기: %s", quality_error)
    request_limit = _openrouter_free_request_limit()
    stored = _safe_usage_call(
        ai_usage_store.record_request,
        quality_blocked=bool(cached),
        openrouter_request_limit=request_limit,
    ) or {}
    openrouter_row = _provider_row(stored, "openrouter")
    openrouter_remaining = int(
        openrouter_row.get("request_remaining")
        if openrouter_row.get("request_remaining") is not None
        else request_limit
    )

    if _openrouter_client and _has_budget(stored, max_tokens) and openrouter_remaining > 0:
        openrouter_exhausted = False
        for model in _model_chain():
            for attempt in range(3):
                if openrouter_remaining <= 0:
                    issue_codes.append("rate_limit")
                    openrouter_exhausted = True
                    break
                used_tokens = 0
                openrouter_remaining -= 1
                try:
                    out, used_tokens = _call_openrouter_model(model, system, user, max_tokens)
                    quality_error = ai_output_quality_error(out)
                    if not quality_error:
                        token_total = _safe_usage_call(
                            ai_usage_store.record_provider_result,
                            "openrouter",
                            model,
                            success=True,
                            tokens=used_tokens,
                        )
                        _cache_set(cache_key, out)
                        if isinstance(token_total, int) and token_total >= OPENROUTER_WARN_THRESHOLD:
                            logger.warning(
                                "OpenRouter 토큰 %d/%d 사용 (%.0f%%)",
                                token_total,
                                OPENROUTER_DAILY_LIMIT,
                                token_total / OPENROUTER_DAILY_LIMIT * 100,
                            )
                        logger.info("OpenRouter 성공: %s", model)
                        return AIResult(out)
                    raise ValueError(f"AI 출력 품질 미달: {quality_error}")
                except Exception as e:
                    code = _classify_ai_error(e)
                    issue_codes.append(code)
                    _safe_usage_call(
                        ai_usage_store.record_provider_result,
                        "openrouter",
                        model,
                        success=False,
                        quality_blocked=code in {"format_error", "empty_output"},
                        tokens=used_tokens,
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
            if openrouter_exhausted:
                break
    elif _openrouter_client:
        if openrouter_remaining <= 0:
            issue_codes.append("rate_limit")
            logger.warning("OpenRouter 무료 요청 한도 도달 → Groq fallback 시도")
        else:
            issue_codes.append("budget_limit")
            logger.warning("OpenRouter 내부 무료 토큰 한도 도달 → Groq fallback 시도")
    else:
        issue_codes.append("not_configured")
        logger.warning("OPENROUTER_API_KEY 미설정 → Groq fallback 시도")

    groq_limit_reason = _groq_limit_reason(stored)
    if groq_limit_reason:
        issue_codes.append("rate_limit")
        logger.warning("Groq %s 소진 → 계산 설명 사용", groq_limit_reason)
    elif not _groq_client:
        issue_codes.append("not_configured")
        logger.warning("GROQ_API_KEY 미설정 → 계산 설명 사용")
    elif len(system) + len(user) > _GROQ_MAX_INPUT_CHARS:
        issue_codes.append("provider_error")
        logger.warning("Groq 입력 크기 제한 초과 → 계산 설명 사용")
    elif max_tokens > _GROQ_MAX_OUTPUT_TOKENS:
        issue_codes.append("provider_error")
        logger.warning("Groq 출력 크기 제한 초과 → 계산 설명 사용")
    else:
        model = _groq_model()
        for attempt in range(3):
            limits: dict[str, object] = {}
            try:
                out, limits = _call_groq(system, user, max_tokens)
                quality_error = ai_output_quality_error(out)
                if quality_error:
                    raise ValueError(f"AI 출력 품질 미달: {quality_error}")
                _safe_usage_call(
                    ai_usage_store.record_provider_result,
                    "groq",
                    model,
                    success=True,
                    limits=limits,
                )
                _cache_set(cache_key, out)
                logger.info("Groq fallback 성공")
                return AIResult(out)
            except Exception as e:
                response_headers = getattr(getattr(e, "response", None), "headers", None)
                limits.update(_groq_rate_limits(response_headers))
                code = _classify_ai_error(e)
                issue_codes.append(code)
                _safe_usage_call(
                    ai_usage_store.record_provider_result,
                    "groq",
                    model,
                    success=False,
                    quality_blocked=code in {"format_error", "empty_output"},
                    limits=limits,
                )
                if _is_permanent_error(e):
                    logger.warning("Groq 영구 오류 감지: %s", e)
                    break
                limit_exhausted = any(
                    limits.get(key) is not None and int(limits[key]) <= 0
                    for key in ("request_remaining", "token_remaining")
                )
                err = str(e).lower()
                if (
                    not limit_exhausted
                    and ("429" in str(e) or "rate" in err or "quota" in err or "503" in str(e))
                    and attempt < 2
                ):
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
