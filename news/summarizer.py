# summarizer.py
# AI LLM 관리 — OpenRouter(primary) + Groq/Gemini fallback
#
# 우선순위: OpenRouter → Groq fallback → Gemini fallback
# Groq Token Bucket: 일일 90k 토큰 한도 (fallback용 보수적 관리)

import os
import logging
from datetime import date
from openai import OpenAI
from groq import Groq
from config import (
    OPENROUTER_API_KEY,
    CEREBRAS_API_KEY,
    TOGETHER_API_KEY,
    GROQ_API_KEY,
    GEMINI_API_KEY,
)

logger = logging.getLogger("sori.llm")

# OpenRouter 무료 모델 후보군 (순차 fallback)
# 주의: free 모델 가용성은 수시로 바뀌므로 실패 시 자동으로 다음 모델로 진행한다.
OPENROUTER_FREE_MODELS = [
    "openrouter/free",
    "nvidia/nemotron-3-super:free",
    "deepseek/deepseek-r1:free",
    "qwen/qwen-2.5-72b-instruct:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "arcee-ai/trinity-large-preview:free",
    "z-ai/glm-4.5-air:free",
    "openrouter/elephant:free",
]

# ─────────────────────────────────────────
# AI 클라이언트 초기화
# ─────────────────────────────────────────

_openrouter_client = OpenAI(
    api_key=OPENROUTER_API_KEY,
    base_url="https://openrouter.ai/api/v1",
) if OPENROUTER_API_KEY else None

_cerebras_client = OpenAI(
    api_key=CEREBRAS_API_KEY,
    base_url="https://api.cerebras.ai/v1",
) if CEREBRAS_API_KEY else None

_together_client = OpenAI(
    api_key=TOGETHER_API_KEY,
    base_url="https://api.together.xyz/v1",
) if TOGETHER_API_KEY else None

_groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None
_gemini_client = None

# ─────────────────────────────────────────
# Token Bucket — Groq fallback 한도 관리
# ─────────────────────────────────────────

GROQ_DAILY_LIMIT = 90_000   # 100k 중 90k만 사용 (여유분 10k)
GROQ_WARN_THRESHOLD = 70_000  # 70% 소진 시 경고

_token_count = 0
_token_date = date.today()


def _check_token_reset():
    """자정 지나면 카운터 리셋."""
    global _token_count, _token_date
    if date.today() != _token_date:
        logger.info("Groq Token Bucket 리셋 (어제 사용: %d토큰)", _token_count)
        _token_count = 0
        _token_date = date.today()


def _add_tokens(n: int):
    """Groq 사용 토큰 누적 (fallback 추적용)."""
    global _token_count
    _token_count += n
    if _token_count >= GROQ_WARN_THRESHOLD:
        logger.warning("Groq fallback 토큰 %d/%d 사용 (%.0f%%)",
                       _token_count, GROQ_DAILY_LIMIT,
                       _token_count / GROQ_DAILY_LIMIT * 100)


def _has_groq_budget(max_tokens: int) -> bool:
    """Groq fallback 여유가 있는지."""
    _check_token_reset()
    return _token_count + max_tokens <= GROQ_DAILY_LIMIT


def get_token_usage() -> dict:
    """현재 토큰 사용량 조회 (외부용)."""
    _check_token_reset()
    primary_model = os.getenv("OPENROUTER_MODEL", "openai/gpt-4.1-mini")
    return {
        "primary_status": "OpenRouter 활성 (Primary)" if _openrouter_client else "미설정",
        "primary_model": primary_model,
        "openrouter_free_chain": "활성" if _openrouter_client else "미설정",
        "cerebras_status": "활성 (Fallback)" if _cerebras_client else "미설정",
        "together_status": "활성 (Fallback)" if _together_client else "미설정",
        "groq_used": _token_count,
        "groq_limit": GROQ_DAILY_LIMIT,
        "groq_remaining": max(0, GROQ_DAILY_LIMIT - _token_count),
        "groq_pct": round(_token_count / GROQ_DAILY_LIMIT * 100, 1),
    }


# ─────────────────────────────────────────
# AI 호출 — OpenRouter / Groq / Gemini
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


def _call_openrouter(system: str, user: str, max_tokens: int = 400) -> str:
    model = os.getenv("OPENROUTER_MODEL", "openai/gpt-4.1-mini")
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
    if msg.content:
        return msg.content.strip()
    return ""


def _call_openrouter_with_model(model: str, system: str, user: str, max_tokens: int = 400) -> str:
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
    if msg.content:
        return msg.content.strip()
    return ""


def _call_openrouter_free_chain(system: str, user: str, max_tokens: int = 400) -> str | None:
    """
    OpenRouter 무료 모델 체인을 순차 시도.
    특정 모델이 비활성/쿼터초과/오류여도 다음 후보로 계속 진행한다.
    """
    for model in OPENROUTER_FREE_MODELS:
        try:
            out = _call_openrouter_with_model(model, system, user, max_tokens)
            if out:
                logger.info("OpenRouter free fallback 성공: %s", model)
                return out
            logger.warning("OpenRouter free fallback 빈응답: %s", model)
        except Exception as e:
            logger.warning("OpenRouter free fallback 실패 (%s): %s", model, e)
    return None


def _call_cerebras(system: str, user: str, max_tokens: int = 400) -> str:
    model = os.getenv("CEREBRAS_MODEL", "qwen-3-235b-a22b-instruct-2507")
    resp = _cerebras_client.chat.completions.create(
        model=model,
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


def _call_together(system: str, user: str, max_tokens: int = 400) -> str:
    model = os.getenv("TOGETHER_MODEL", "meta-llama/Llama-3.3-70B-Instruct-Turbo-Free")
    resp = _together_client.chat.completions.create(
        model=model,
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


def _call_groq(system: str, user: str, max_tokens: int = 400) -> str:
    response = _groq_client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0.1,
    )
    # 실제 사용 토큰 추적 (fallback용)
    usage = getattr(response, "usage", None)
    if usage:
        _add_tokens(usage.total_tokens)
    else:
        _add_tokens(max_tokens)  # 추정치
    return response.choices[0].message.content.strip()


def _call_gemini(system: str, user: str, max_tokens: int = 400) -> str:
    from google import genai
    from google.genai import types
    global _gemini_client
    if _gemini_client is None and GEMINI_API_KEY:
        _gemini_client = genai.Client(api_key=GEMINI_API_KEY)
    resp = _gemini_client.models.generate_content(
        model="gemini-2.0-flash-lite",
        contents=user,
        config=types.GenerateContentConfig(
            system_instruction=system or "You are a helpful assistant.",
            max_output_tokens=max_tokens,
            temperature=0.1,
        ),
    )
    return resp.text.strip()


def _call_ai(system: str, user: str, max_tokens: int = 400) -> str:
    """
    Auto-Fallback 체인.
    1. OpenRouter primary
    2. OpenRouter 실패 → OpenRouter free chain
    3. Cerebras fallback
    4. Together fallback
    5. Groq fallback (토큰 한도 내)
    6. Groq 실패 or 한도 소진 → Gemini fallback
    7. 모두 실패 → None
    """
    # ── OpenRouter primary ───────────────────
    if _openrouter_client:
        try:
            result = _call_openrouter(system, user, max_tokens)
            if not result:
                raise ValueError("OpenRouter 반환값 비어있음")
            return result
        except Exception as e:
            logger.warning("OpenRouter 오류 → OpenRouter free chain fallback: %s", e)
            # 1차 실패 시 OpenRouter 무료 모델 체인으로 즉시 전환
            free_result = _call_openrouter_free_chain(system, user, max_tokens)
            if free_result:
                return free_result
            logger.warning("OpenRouter free chain 실패 → Cerebras fallback")
    else:
        logger.info("OpenRouter API 키 없음 → Cerebras fallback")

    # ── Cerebras fallback ────────────────────
    if _cerebras_client:
        try:
            out = _call_cerebras(system, user, max_tokens)
            if out:
                return out
            logger.warning("Cerebras fallback 빈응답")
        except Exception as e:
            logger.warning("Cerebras fallback 실패 → Together fallback: %s", e)
    else:
        logger.info("Cerebras API 키 없음 → Together fallback")

    # ── Together fallback ────────────────────
    if _together_client:
        try:
            out = _call_together(system, user, max_tokens)
            if out:
                return out
            logger.warning("Together fallback 빈응답")
        except Exception as e:
            logger.warning("Together fallback 실패 → Groq fallback: %s", e)
    else:
        logger.info("Together API 키 없음 → Groq fallback")

    # ── Groq fallback ────────────────────────
    if _groq_client and _has_groq_budget(max_tokens):
        try:
            return _call_groq(system, user, max_tokens)
        except Exception as e:
            err = str(e).lower()
            if "429" in str(e) or "rate" in err or "quota" in err:
                logger.warning("Groq rate limit → Gemini fallback")
            else:
                logger.error("Groq 오류: %s", e)
    elif _groq_client and not _has_groq_budget(max_tokens):
        logger.info("Groq 토큰 한도 도달 (%d/%d) → Gemini fallback",
                     _token_count, GROQ_DAILY_LIMIT)

    # ── Gemini 폭백 ──────────────────────────
    if GEMINI_API_KEY:
        try:
            return _call_gemini(system, user, max_tokens)
        except Exception as e:
            logger.error("Gemini 실패: %s", e)

    # 3사 모두 실패
    try:
        from telegram_bot.sender import send_error_alert
        send_error_alert(
            "AI API 전체 실패 (OpenRouter→FreeChain→Cerebras→Together→Groq→Gemini)",
            Exception("6개 경로 모두 응답 실패 또는 반환값 없음"),
        )
    except Exception:
        pass
    return None


def call_ai(system: str, user: str, max_tokens: int = 1500) -> str:
    """외부에서 AI 폭백 체인을 직접 호출할 때 사용 (analyzer.py 등)."""
    return _call_ai(system, user, max_tokens)


# ─────────────────────────────────────────
# 공개 함수 — 뉴스 처리용
# ─────────────────────────────────────────

def simplify(text: str) -> str:
    """RSS/브리핑용: 어려운 용어에만 (뜻) 추가."""
    if not text or not text.strip():
        return text
    result = _call_ai(_SYSTEM_TERM, text)
    return result if result else text


def summarize_catchup(messages: list[str]) -> str:
    """오프라인 동안 쌓인 채널 메시지들을 종합 요약."""
    if not messages:
        return ""
    combined = "\n\n---\n\n".join(messages[:30])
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
- 서론, 마무리, 사고 과정, 주의사항, 구조 설명, 계획 등 절대 금지
- 오직 최종 요약 결과만 출력

속보들:
{combined}"""

    result = _call_ai(
        "주식/경제 속보 요약 전문가. 오직 최종 요약 본문만 출력. "
        "서론, 마무리, 사고 과정, 분석 단계, 주의사항, 계획 수립, 구조 설명 등은 절대 출력하지 않음. "
        "중간 내용 하나도 허용하지 않음.",
        prompt,
        max_tokens=2000,
    )
    return result or ""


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
