# summarizer.py
# AI를 이용해서 뉴스를 처리하는 파일
# 우선순위: Groq → Gemini → 원문 그대로

from groq import Groq
from config import GROQ_API_KEY, GEMINI_API_KEY

_groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

_SYSTEM_TERM = """
너는 주식 뉴스 텍스트에서 일반인이 모를 전문 경제/금융 용어에만 괄호로 짧은 뜻을 추가하는 도구야.

처리 방법:
- 원문을 그대로 유지하면서 어려운 전문 용어 뒤에만 (뜻) 추가
- 괄호 안 설명은 한국어로 10글자 이내
- 어려운 용어 없으면 원문 그대로 반환

풀이할 용어 예시: 유상증자, 무상증자, 공매도, 숏커버링, 수주, 밸류업, IPO, EPS, PER, PBR, ROE, 파생상품, 컨센서스, 어닝서프라이즈, 사이드카, 서킷브레이커, VI발동, 인수전

풀이하지 않을 것: 상한가, 하한가, 순매수, 순매도, 공시, 패닉, 달러, 미국, 주가, 손실, 계약, 협력, 급등, 급락 같은 주식 투자자라면 아는 단어

절대 금지: 문장 추가, 요약, 설명 텍스트 출력
"""



def _call_groq(system: str, user: str, max_tokens: int = 400) -> str:
    response = _groq_client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0.1,
    )
    return response.choices[0].message.content.strip()


def _call_gemini(system: str, user: str, max_tokens: int = 400) -> str:
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=GEMINI_API_KEY)
    resp = client.models.generate_content(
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
    """Groq → Gemini 순으로 폴백"""
    if _groq_client:
        try:
            return _call_groq(system, user, max_tokens)
        except Exception as e:
            print(f"⚠️ Groq 실패: {e}")

    if GEMINI_API_KEY:
        try:
            return _call_gemini(system, user, max_tokens)
        except Exception as e:
            print(f"⚠️ Gemini 실패: {e}")

    return None


def call_ai(system: str, user: str, max_tokens: int = 1500) -> str:
    """외부에서 AI 폴백 체인을 직접 호출할 때 사용 (analyzer.py 등)"""
    return _call_ai(system, user, max_tokens)


def simplify(text: str) -> str:
    """RSS/브리핑용: 어려운 용어에만 (뜻) 추가"""
    if not text or not text.strip():
        return text
    result = _call_ai(_SYSTEM_TERM, text)
    return result if result else text


def summarize_catchup(messages: list[str]) -> str:
    """
    오프라인 동안 쌓인 채널 메시지들을 종합 요약.
    재접속 시 한 번 호출.
    """
    if not messages:
        return ""
    combined = "\n\n---\n\n".join(messages[:30])  # 최대 30개
    prompt = f"""아래는 내가 오프라인인 동안 주식/경제 채널들에 올라온 속보들이야.
투자자 관점에서 핵심만 골라 종합 정리해줘. 한국어로.

규칙:
- 같은 주제(테마, 종목, 이슈)는 하나로 묶어서
- 항목마다 1~2줄, 중요도 높은 것부터
- 어려운 경제/금융 용어엔 (짧은뜻) 추가
- 불필요한 서론/마무리 문장 금지
- 각 항목 앞에 이모지 붙여서 (📈 호재 / 📉 악재 / ➡️ 중립)

속보 목록:
{combined}"""

    result = _call_ai("너는 주식/경제 속보를 종합 요약하는 AI야.", prompt, max_tokens=1000)
    return result or ""


def simplify_batch(titles: list[str]) -> list[str]:
    """
    제목 여러 개를 한 번의 AI 호출로 처리.
    토큰 절약용 — 개별 simplify() 대신 이걸 쓰세요.
    """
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

    # 번호 파싱해서 원래 리스트 길이에 맞게 반환
    out = list(titles)  # 실패 시 원문 유지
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
