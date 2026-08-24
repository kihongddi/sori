# ai_client.py
# 설명문 생성용 AI 관리 — 무료 OpenRouter + 제한된 Groq fallback
#
# 우선순위: OPENROUTER_MODEL → OPENROUTER_FALLBACK_* 순서

import os
import logging
import time
import hashlib
import re
from datetime import date
from openai import OpenAI
from utils.ai_output_guard import has_prompt_draft_artifacts
from config import OPENROUTER_API_KEY, GROQ_API_KEY

logger = logging.getLogger("sori.llm")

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
_token_date = date.today()
_provider_health: dict[str, dict[str, str | bool | None]] = {}
_last_success_provider = ""
_last_success_model = ""
_ai_cache: dict[str, dict[str, float | str]] = {}
_AI_CACHE_TTL_SEC = int(os.getenv("AI_CACHE_TTL_SEC", "600"))
_GROQ_DAILY_CALL_LIMIT = int(os.getenv("GROQ_DAILY_CALL_LIMIT", "5"))
_GROQ_MAX_INPUT_CHARS = int(os.getenv("GROQ_MAX_INPUT_CHARS", "12000"))
_GROQ_MAX_OUTPUT_TOKENS = int(os.getenv("GROQ_MAX_OUTPUT_TOKENS", "900"))
_groq_call_count = 0
_groq_call_date = date.today()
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
    """자정 지나면 카운터 리셋."""
    global _token_count, _token_date, _cache_hits, _cache_misses
    if date.today() != _token_date:
        logger.info("OpenRouter Token Bucket 리셋 (어제 사용: %d토큰)", _token_count)
        _token_count = 0
        _token_date = date.today()
        _ai_cache.clear()
        _cache_hits = 0
        _cache_misses = 0


def _add_tokens(n: int):
    """OpenRouter 사용 토큰 누적."""
    global _token_count
    _token_count += n
    if _token_count >= OPENROUTER_WARN_THRESHOLD:
        logger.warning(
            "OpenRouter 토큰 %d/%d 사용 (%.0f%%)",
            _token_count,
            OPENROUTER_DAILY_LIMIT,
            _token_count / OPENROUTER_DAILY_LIMIT * 100,
        )


def _has_budget(max_tokens: int) -> bool:
    """OpenRouter 호출 여유가 있는지."""
    _check_token_reset()
    return _token_count + max_tokens <= OPENROUTER_DAILY_LIMIT


def _model_chain() -> list[str]:
    chain = [
        os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3-nano-30b-a3b:free"),
        os.getenv("OPENROUTER_FALLBACK_1", "nvidia/nemotron-3-nano-30b-a3b:free"),
        os.getenv("OPENROUTER_FALLBACK_2", "openai/gpt-oss-20b:free"),
        os.getenv("OPENROUTER_FALLBACK_3", "google/gemma-3-27b-it:free"),
        os.getenv("OPENROUTER_FALLBACK_4", "meta-llama/llama-3.3-70b-instruct:free"),
    ]
    deduped = []
    for m in chain:
        model = str(m or "").strip()
        if not model:
            continue
        if not model.endswith(":free"):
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
    raw = f"{system}\n---\n{user}\n---\n{max_tokens}\n---\n{','.join(_model_chain())}\n---\n{os.getenv('GROQ_MODEL', 'llama-3.3-70b-versatile')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> str | None:
    global _cache_hits, _cache_misses
    row = _ai_cache.get(key)
    if not row:
        _cache_misses += 1
        return None
    expires_at = float(row.get("expires_at", 0))
    if time.time() > expires_at:
        _ai_cache.pop(key, None)
        _cache_misses += 1
        return None
    _cache_hits += 1
    return str(row.get("value", ""))


def _cache_set(key: str, value: str):
    if not value:
        return
    _ai_cache[key] = {"value": value, "expires_at": time.time() + _AI_CACHE_TTL_SEC}


def _is_permanent_error(e: Exception) -> bool:
    msg = str(e).lower()
    return any(hint in msg for hint in _PERM_ERROR_HINTS)


def get_token_usage() -> dict:
    """현재 토큰 사용량 조회 (외부용)."""
    _check_token_reset()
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
    total_cache = _cache_hits + _cache_misses
    return {
        "primary_provider": "openrouter",
        "primary_status": "OpenRouter 활성 (Primary)" if _openrouter_client else "미설정",
        "primary_model": primary_model,
        "secondary_provider": "groq",
        "secondary_status": "Groq 활성 (External Fallback)" if _groq_client else "미설정",
        "secondary_model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
        "groq_calls": _groq_call_count,
        "groq_call_limit": _GROQ_DAILY_CALL_LIMIT,
        "fallback_models": fallback_models,
        "health": _provider_health,
        "last_success_provider": _last_success_provider,
        "last_success_model": _last_success_model,
        "openrouter_used": _token_count,
        "openrouter_limit": OPENROUTER_DAILY_LIMIT,
        "openrouter_remaining": max(0, OPENROUTER_DAILY_LIMIT - _token_count),
        "openrouter_pct": round(_token_count / OPENROUTER_DAILY_LIMIT * 100, 1),
        "ai_cache_ttl_sec": _AI_CACHE_TTL_SEC,
        "ai_cache_size": len(_ai_cache),
        "ai_cache_hits": _cache_hits,
        "ai_cache_misses": _cache_misses,
        "ai_cache_hit_rate": round((_cache_hits / total_cache) * 100, 1) if total_cache else 0.0,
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
    global _groq_call_count, _groq_call_date
    if not _groq_client:
        raise RuntimeError("GROQ_API_KEY 미설정")
    if date.today() != _groq_call_date:
        _groq_call_date = date.today()
        _groq_call_count = 0
    if _groq_call_count >= _GROQ_DAILY_CALL_LIMIT:
        raise RuntimeError("Groq 일일 호출 한도 도달")
    if len(system) + len(user) > _GROQ_MAX_INPUT_CHARS:
        raise RuntimeError("Groq 입력 크기 제한 초과")
    if max_tokens > _GROQ_MAX_OUTPUT_TOKENS:
        raise RuntimeError("Groq 출력 크기 제한 초과")
    _groq_call_count += 1
    resp = _groq_client.chat.completions.create(
        model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0.1,
    )
    msg = resp.choices[0].message
    if msg.content:
        return msg.content.strip()
    return ""


def _call_ai(system: str, user: str, max_tokens: int = 400, alert_on_fail: bool = True) -> str:
    """
    OpenRouter 모델 체인 fallback.
    1. OPENROUTER_MODEL(primary)
    2. OPENROUTER_FALLBACK_1~
    3. 모두 실패 시 None
    """
    cache_key = _cache_key(system, user, max_tokens)
    cached = _cache_get(cache_key)
    if cached:
        quality_error = _ai_output_quality_error(cached)
        if not quality_error:
            return cached
        _ai_cache.pop(cache_key, None)
        logger.warning("AI 캐시 출력 품질 미달로 폐기: %s", quality_error)

    if _openrouter_client and _has_budget(max_tokens):
        models = _model_chain()
        for idx, model in enumerate(models):
            key = "openrouter_primary" if idx == 0 else f"openrouter_fb_{idx}"
            for attempt in range(3):
                try:
                    out = _call_openrouter_model(model, system, user, max_tokens)
                    quality_error = _ai_output_quality_error(out)
                    if not quality_error:
                        _mark_ok(key)
                        _set_last_success("openrouter", model)
                        _cache_set(cache_key, out)
                        logger.info("OpenRouter 성공: %s", model)
                        return out
                    raise ValueError(f"AI 출력 품질 미달: {quality_error}")
                except Exception as e:
                    _mark_fail(key, e)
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
        logger.warning("OpenRouter 예산 한도 도달 (%d/%d) → Groq fallback 시도", _token_count, OPENROUTER_DAILY_LIMIT)
    else:
        logger.warning("OPENROUTER_API_KEY 미설정 → Groq fallback 시도")

    for attempt in range(3):
        try:
            out = _call_groq(system, user, max_tokens)
            quality_error = _ai_output_quality_error(out)
            if not quality_error:
                _mark_ok("groq_external")
                _set_last_success("groq", os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"))
                _cache_set(cache_key, out)
                logger.info("Groq fallback 성공")
                return out
            raise ValueError(f"AI 출력 품질 미달: {quality_error}")
        except Exception as e:
            _mark_fail("groq_external", e)
            if _is_permanent_error(e):
                logger.warning("Groq 영구 오류 감지: %s", e)
                break
            err = str(e).lower()
            if ("429" in str(e) or "rate" in err or "quota" in err or "503" in str(e)) and attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            logger.warning("Groq fallback 실패: %s", e)
            break

    # 모든 모델 실패는 호출부가 해당 작업의 성공/실패 문맥으로 처리한다.
    # 모델명·provider 상태는 사용자 판단에 필요하지 않으므로 Telegram으로 보내지 않는다.
    if alert_on_fail:
        logger.error("AI 모델 체인 전체 실패 — 호출 작업의 한국어 대체 경로로 전환")
    return None


def call_ai(system: str, user: str, max_tokens: int = 1500, alert_on_fail: bool = True) -> str:
    """설명문 생성용 무료 우선 AI 호출."""
    return _call_ai(system, user, max_tokens, alert_on_fail=alert_on_fail)
