# summarizer.py
# AI LLM 관리 — OpenAI(primary) + Gemini/Groq/Cerebras fallback
#
# 우선순위: OpenAI → Gemini fallback → Groq fallback → Cerebras fallback
# Groq Token Bucket: 일일 90k 토큰 한도 (fallback용 보수적 관리)

import os
import logging
import time
from datetime import date
from openai import OpenAI
from groq import Groq
from config import OPENAI_API_KEY, CEREBRAS_API_KEY, GROQ_API_KEY, GEMINI_API_KEY

logger = logging.getLogger("sori.llm")

# ─────────────────────────────────────────
# AI 클라이언트 초기화
# ─────────────────────────────────────────

_openai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

_cerebras_client = OpenAI(
    api_key=CEREBRAS_API_KEY,
    base_url="https://api.cerebras.ai/v1",
) if CEREBRAS_API_KEY else None

_groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None
_gemini_client = None

# ─────────────────────────────────────────
# Token Bucket — Groq fallback 한도 관리
# ─────────────────────────────────────────

GROQ_DAILY_LIMIT = 90_000   # 100k 중 90k만 사용 (여유분 10k)
GROQ_WARN_THRESHOLD = 70_000  # 70% 소진 시 경고

_token_count = 0
_token_date = date.today()
_provider_health = {
    "openai": {"ok": None, "last_error": "", "last_ok_at": "", "last_fail_at": ""},
    "gemini": {"ok": None, "last_error": "", "last_ok_at": "", "last_fail_at": ""},
    "groq": {"ok": None, "last_error": "", "last_ok_at": "", "last_fail_at": ""},
    "cerebras": {"ok": None, "last_error": "", "last_ok_at": "", "last_fail_at": ""},
}


def _now_str() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _short_err(e: Exception, max_len: int = 160) -> str:
    msg = str(e).replace("\n", " ").strip()
    return msg[:max_len] if len(msg) > max_len else msg


def _mark_ok(provider: str):
    row = _provider_health.get(provider)
    if not row:
        return
    row["ok"] = True
    row["last_error"] = ""
    row["last_ok_at"] = _now_str()


def _mark_fail(provider: str, e: Exception):
    row = _provider_health.get(provider)
    if not row:
        return
    row["ok"] = False
    row["last_error"] = _short_err(e)
    row["last_fail_at"] = _now_str()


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
    primary_model = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
    return {
        "primary_status": "OpenAI 활성 (Primary)" if _openai_client else "미설정",
        "primary_model": primary_model,
        "gemini_status": "활성 (Fallback)" if GEMINI_API_KEY else "미설정",
        "cerebras_status": "활성 (Fallback)" if _cerebras_client else "미설정",
        "groq_status": "활성 (Fallback)" if _groq_client else "미설정",
        "health": _provider_health,
        "groq_used": _token_count,
        "groq_limit": GROQ_DAILY_LIMIT,
        "groq_remaining": max(0, GROQ_DAILY_LIMIT - _token_count),
        "groq_pct": round(_token_count / GROQ_DAILY_LIMIT * 100, 1),
    }


# ─────────────────────────────────────────
# AI 호출 — OpenAI / Gemini / Groq / Cerebras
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


def _call_openai(system: str, user: str, max_tokens: int = 400) -> str:
    model = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
    resp = _openai_client.chat.completions.create(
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


def _call_cerebras(system: str, user: str, max_tokens: int = 400) -> str:
    model = os.getenv("CEREBRAS_MODEL", "qwen-3-235b-a22b-instruct-2507")
    last_err = None
    for i in range(3):
        try:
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
                logger.info("Cerebras fallback 성공")
                return msg.content.strip()
            return ""
        except Exception as e:
            last_err = e
            err = str(e).lower()
            if ("429" in str(e) or "queue" in err or "traffic" in err) and i < 2:
                time.sleep(1.0 * (i + 1))
                continue
            raise
    if last_err:
        raise last_err
    return ""


def _call_groq(system: str, user: str, max_tokens: int = 400) -> str:
    last_err = None
    for i in range(3):
        try:
            response = _groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user",   "content": user},
                ],
                max_tokens=max_tokens,
                temperature=0.1,
            )
            usage = getattr(response, "usage", None)
            if usage:
                _add_tokens(usage.total_tokens)
            else:
                _add_tokens(max_tokens)
            return response.choices[0].message.content.strip()
        except Exception as e:
            last_err = e
            err = str(e).lower()
            if ("429" in str(e) or "rate" in err or "quota" in err or "503" in str(e)) and i < 2:
                time.sleep(0.8 * (i + 1))
                continue
            raise
    if last_err:
        raise last_err
    return ""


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


def _call_ai(system: str, user: str, max_tokens: int = 400, alert_on_fail: bool = True) -> str:
    """
    Auto-Fallback 체인.
    1. OpenAI primary
    2. OpenAI 실패 → Gemini fallback
    3. Gemini 실패 → Groq fallback (토큰 한도 내)
    4. Groq 실패/한도소진 → Cerebras fallback
    5. 모두 실패 → None
    """
    # ── OpenAI primary ───────────────────────
    if _openai_client:
        try:
            result = _call_openai(system, user, max_tokens)
            if not result:
                raise ValueError("OpenAI 반환값 비어있음")
            _mark_ok("openai")
            return result
        except Exception as e:
            _mark_fail("openai", e)
            logger.warning("OpenAI 오류 → Gemini fallback: %s", e)
    else:
        logger.info("OpenAI API 키 없음 → Gemini fallback")

    # ── Gemini fallback ──────────────────────
    if GEMINI_API_KEY:
        try:
            out = _call_gemini(system, user, max_tokens)
            if out:
                logger.info("Gemini fallback 성공")
                _mark_ok("gemini")
                return out
            logger.warning("Gemini fallback 빈응답")
        except Exception as e:
            _mark_fail("gemini", e)
            logger.warning("Gemini fallback 실패 → Groq fallback: %s", e)
    else:
        logger.info("Gemini API 키 없음 → Groq fallback")

    # ── Groq fallback ────────────────────────
    if _groq_client and _has_groq_budget(max_tokens):
        try:
            out = _call_groq(system, user, max_tokens)
            if out:
                logger.info("Groq fallback 성공")
                _mark_ok("groq")
                return out
            logger.warning("Groq fallback 빈응답")
        except Exception as e:
            _mark_fail("groq", e)
            err = str(e).lower()
            if "429" in str(e) or "rate" in err or "quota" in err or "402" in str(e):
                logger.warning("Groq rate/quota limit → Cerebras fallback")
            else:
                logger.warning("Groq 오류 → Cerebras fallback: %s", e)
    elif _groq_client and not _has_groq_budget(max_tokens):
        logger.info("Groq 토큰 한도 도달 (%d/%d) → Cerebras fallback",
                     _token_count, GROQ_DAILY_LIMIT)

    # ── Cerebras fallback ────────────────────
    if _cerebras_client:
        try:
            out = _call_cerebras(system, user, max_tokens)
            if out:
                _mark_ok("cerebras")
                return out
            logger.warning("Cerebras fallback 빈응답")
        except Exception as e:
            _mark_fail("cerebras", e)
            logger.error("Cerebras fallback 실패: %s", e)

    # 4사 모두 실패
    if alert_on_fail:
        try:
            from telegram_bot.sender import send_error_alert
            send_error_alert(
                "AI API 전체 실패 (OpenAI→Gemini→Groq→Cerebras)",
                Exception("4개 AI 경로 모두 응답 실패 또는 반환값 없음"),
            )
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
