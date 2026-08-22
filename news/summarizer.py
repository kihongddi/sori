# summarizer.py
# AI LLM 관리 — OpenRouter 단일 게이트웨이 + 모델 fallback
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
_critical_alert_sent = False
_fallback_alert_sent = False
_last_success_provider = ""
_last_success_model = ""
_ai_cache: dict[str, dict[str, float | str]] = {}
_AI_CACHE_TTL_SEC = int(os.getenv("AI_CACHE_TTL_SEC", "600"))
_PERM_ERROR_HINTS = ("401", "403", "invalid_api_key", "authentication", "unauthorized", "forbidden")
_UNSTABLE_OPENROUTER_META_MODELS = {"openrouter/free", "openrouter/auto"}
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
        os.getenv("OPENROUTER_MODEL", "openrouter/free"),
        os.getenv("OPENROUTER_FALLBACK_1", "nvidia/nemotron-3-nano-30b-a3b:free"),
        os.getenv("OPENROUTER_FALLBACK_2", "openai/gpt-oss-20b:free"),
        os.getenv("OPENROUTER_FALLBACK_3", "google/gemma-3-27b-it:free"),
        os.getenv("OPENROUTER_FALLBACK_4", "meta-llama/llama-3.3-70b-instruct:free"),
    ]
    deduped = []
    allow_meta = os.getenv("OPENROUTER_ALLOW_META_MODEL", "0").strip().lower() in {"1", "true", "yes"}
    for m in chain:
        model = str(m or "").strip()
        if not model:
            continue
        if model in _UNSTABLE_OPENROUTER_META_MODELS and not allow_meta:
            logger.warning("OpenRouter meta model 제외: %s (OPENROUTER_ALLOW_META_MODEL=1 로 허용 가능)", model)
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
    primary_model = models[0]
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
# AI 호출 — OpenRouter 모델 체인
# ─────────────────────────────────────────

_SYSTEM_TERM = """
너는 주식 뉴스 텍스트에서 일반인이 모를 전문 경제/금융 용어에만 괄호로 짧은 뜻을 추가하는 도구야.

처리 방법:
- 원문을 그대로 유지하면서 어려운 전문 용어 뒤에만 (뜻) 추가
- 괄호 안 설명은 한국어로 10글자 이내
- 어려운 용어 없으면 원문 그대로 반환

풀이할 용어 예시: 유상증자, 무상증자, 공매도, 숏커버링, 수주, 밸류업, IPO, EPS, PER, PBR, ROE, 파생상품, 컨센서스, 어닝서프라이즈, 사이드카, 서킷브레이커, VI발동, 인수전

풀이하지 않을 것: 상한가, 하한가, 순매수, 순매도, 공시, 패닉, 달러, 미국, 주가, 손실, 계약, 협력, 급등, 급락 같은 주식 투자자라면 아는 단어

절대 금지: 문장 추가, 요약, 설명 텍스트 출력, 한자(漢字) 사용
"""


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
    if not _groq_client:
        raise RuntimeError("GROQ_API_KEY 미설정")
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

                # 2순위 fallback 성공 시 알람 (OpenRouter 실패 → Groq 사용 중)
                if alert_on_fail:
                    try:
                        global _fallback_alert_sent
                        if not _fallback_alert_sent:
                            from telegram_bot.sender import send_message
                            send_message("⚠️ AI 폭백: OpenRouter 모두 실패 → Groq fallback 응답 수신.")
                            _fallback_alert_sent = True
                    except Exception:
                        pass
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

    # 3순위까지 실패
    if alert_on_fail:
        try:
            global _critical_alert_sent
            if not _critical_alert_sent:
                from telegram_bot.sender import send_message
                send_message("🚨 AI 긴급: OpenRouter/Groq 모두 실패. 즉시 확인 필요.")
                _critical_alert_sent = True
        except Exception:
            pass
    return None


def call_ai(system: str, user: str, max_tokens: int = 1500, alert_on_fail: bool = True) -> str:
    """외부에서 AI 폭백 체인을 직접 호출할 때 사용 (analyzer.py 등)."""
    return _call_ai(system, user, max_tokens, alert_on_fail=alert_on_fail)


# ─────────────────────────────────────────
# 공개 함수 — 뉴스 처리용
# ─────────────────────────────────────────

def simplify(text: str) -> str:
    """RSS/브리핑용: 어려운 용어에만 (뜻) 추가."""
    if not text or not text.strip():
        return text
    result = _call_ai(_SYSTEM_TERM, text)
    return result if result else text


def _dedupe_messages(messages: list[str], *, limit: int = 40) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for msg in messages:
        text = re.sub(r"\s+", " ", str(msg or "")).strip()
        if not text:
            continue
        key = text.lower()[:180]
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def _english_ratio(text: str) -> float:
    letters = [ch for ch in str(text or "") if ch.isalpha()]
    if not letters:
        return 0.0
    ascii_letters = [ch for ch in letters if ch.isascii()]
    return len(ascii_letters) / len(letters)


def _clean_catchup_summary(text: str) -> str:
    """
    아침 브리핑용 AI 출력 후처리.
    영어 원문 나열, 번호 목록, 중복 줄이 텔레그램에 그대로 나가지 않게 막는다.
    """
    cleaned_lines: list[str] = []
    seen: set[str] = set()
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            if cleaned_lines and cleaned_lines[-1]:
                cleaned_lines.append("")
            continue
        if re.match(r"^\d+\.\s", line):
            continue
        if "Telegram:" in line or "프리마켓 뉴스:" in line:
            continue
        if not re.search(r"[가-힣]", line) and _english_ratio(line) >= 0.55:
            continue
        key = re.sub(r"\s+", " ", line).lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned_lines.append(line)

    while cleaned_lines and cleaned_lines[-1] == "":
        cleaned_lines.pop()
    return "\n".join(cleaned_lines).strip()


def _fallback_korean_catchup_summary(messages: list[str]) -> str:
    korean_titles = []
    for msg in _dedupe_messages(messages, limit=12):
        text = re.sub(r"^\[[^\]]+\]\s*", "", msg).strip()
        if not re.search(r"[가-힣]", text):
            continue
        korean_titles.append(text[:90])
        if len(korean_titles) >= 8:
            break
    if not korean_titles:
        return (
            "[아침 뉴스]\n"
            "- 영문 원문 뉴스 비중이 높아 한국어 요약 품질이 기준에 못 미쳤습니다.\n"
            "- 원문을 그대로 보내지 않도록 이번 브리핑에서는 영어 제목 나열을 생략했습니다."
        )
    lines = ["[아침 뉴스]"]
    lines.extend(f"- {title}" for title in korean_titles)
    return "\n".join(lines)


def summarize_catchup(messages: list[str]) -> str:
    """오프라인 동안 쌓인 채널 메시지들을 종합 요약."""
    if not messages:
        return ""
    deduped = _dedupe_messages(messages, limit=40)
    combined = "\n\n---\n\n".join(deduped[:30])
    prompt = f"""아래 주식/경제 속보들을 투자자 관점에서 종합 정리하세요.

출력 예시:
[지정학적 리스크/중동]
- 📉 내용 (1~2줄)
- 📉 내용 (1~2줄)

[연준/금리]
- 📈 내용 (1~2줄)

[방산]
- 📈 내용 (1~2줄)

규칙:
- 같은 주제는 [대괄호] 헤더로 묶기
- 각 항목은 '- '로 시작, 이모지 포함
- 1~2줄로 짧게, 중요도 높은 것부터
- 어려운 용어엔 (짧은뜻) 추가
- 반드시 한국어로만 작성
- 영어 원문 제목을 그대로 복사하지 말고 한국어로 요약
- 번호 목록(예: 1., 2., 23.) 출력 금지
- 같은 문장, 같은 뉴스, 같은 표현 반복 금지
- 전체는 최대 12개 항목까지만
- 서론, 마무리, 사고 과정, 주의사항, 구조 설명, 계획 등 절대 금지
- 오직 최종 요약 결과만 출력

속보들:
{combined}"""

    result = _call_ai(
        "주식/경제 속보 요약 전문가. 반드시 한국어로만 답한다. "
        "영어 원문 제목, 번호 목록, 중복 문장 출력 금지. 오직 최종 요약 본문만 출력. "
        "서론, 마무리, 사고 과정, 분석 단계, 주의사항, 계획 수립, 구조 설명 등은 절대 출력하지 않음.",
        prompt,
        max_tokens=2000,
    )
    cleaned = _clean_catchup_summary(result or "")
    if not cleaned or _english_ratio(cleaned) >= 0.45:
        logger.warning("아침 뉴스 AI 요약 품질 미달 — 한국어 fallback 사용")
        return _fallback_korean_catchup_summary(deduped)
    return cleaned


def simplify_batch(titles: list[str]) -> list[str]:
    """제목 여러 개를 한 번의 AI 호출로 처리 (토큰 절약)."""
    if not titles:
        return titles

    numbered = "\n".join(f"{i+1}. {t}" for i, t in enumerate(titles))
    prompt = (
        "아래 뉴스 제목 목록에서, 일반인이 모를 어려운 경제/금융 용어 뒤에만 (짧은뜻) 추가해줘. "
        "번호와 제목 순서는 절대 바꾸지 말고, 번호 포함해서 그대로 반환해. "
        "용어 없으면 원문 그대로. 설명 텍스트 추가 금지.\n\n"
        + numbered
    )
    result = _call_ai(_SYSTEM_TERM, prompt, max_tokens=1500)
    if not result:
        return titles

    out = list(titles)
    for line in result.splitlines():
        line = line.strip()
        if not line:
            continue
        dot = line.find(".")
        if dot > 0 and line[:dot].isdigit():
            idx = int(line[:dot]) - 1
            if 0 <= idx < len(titles):
                out[idx] = line[dot+1:].strip()
    return out
