# stock/analyzer.py
# 뉴스(RAG) + 기술적 지표를 결합해서 매수/매도/관망 추천
# 참고: TradingAgents 멀티 에이전트 토론 구조 (github.com/TauricResearch/TradingAgents)
#
# TradingAgents 구조에서 차용한 아이디어:
# - 기술 분석가 + 뉴스 분석가 + 감성 분석가가 각각 판단
# - 최종 결정은 모든 신호를 종합한 LLM 호출
# 소리봇 적용: 에이전트 분리 대신 단일 프롬프트에 역할 구분으로 단순화

import asyncio
import logging
from stock.data import get_ohlcv, get_info
from stock.indicators import get_all_indicators

logger = logging.getLogger("sori.stock.analyzer")


def build_analysis_prompt(symbol: str, indicators: dict, news_snippets: list[str], info: dict) -> str:
    """
    기술적 지표 + 뉴스 + 종목 정보를 하나의 분석 프롬프트로 조합.
    """
    rsi = indicators.get("rsi", "N/A")
    ma = indicators.get("ma", {})
    volume = indicators.get("volume", {})
    price = indicators.get("price", {})

    # 이동평균 정배열/역배열 판단
    ma_signal = "N/A"
    if ma.get(5) and ma.get(20) and ma.get(60):
        if ma[5] > ma[20] > ma[60]:
            ma_signal = "정배열 (단기 강세)"
        elif ma[5] < ma[20] < ma[60]:
            ma_signal = "역배열 (단기 약세)"
        else:
            ma_signal = "혼조"

    news_text = "\n".join(f"- {n}" for n in news_snippets) if news_snippets else "- 관련 뉴스 없음"

    return f"""당신은 주식 분석 전문가입니다. 아래 데이터를 분석해서 매수/매도/관망 중 하나를 추천하고 근거를 제시하세요.

## 종목: {symbol}
- 현재가: {price.get('current', 'N/A')}원 (전일 대비 {price.get('change_pct', 'N/A')}%)
- 시가총액: {info.get('marketCap', 'N/A')}

## 기술적 지표
- RSI(14): {rsi} {"(과매도 구간)" if rsi and rsi < 30 else "(과매수 구간)" if rsi and rsi > 70 else ""}
- 이동평균: MA5={ma.get(5, 'N/A')} / MA20={ma.get(20, 'N/A')} / MA60={ma.get(60, 'N/A')} → {ma_signal}
- 거래량: 오늘 {volume.get('today', 'N/A'):,}주 (5일 평균 대비 {volume.get('ratio', 'N/A')}배 — {volume.get('signal', 'N/A')})

## 최근 관련 뉴스 (RAG)
{news_text}

## 분석 요청
위 데이터를 종합해서:
1. **판단**: 매수 / 매도 / 관망 중 선택
2. **신뢰도**: 높음 / 중간 / 낮음
3. **핵심 근거**: 3줄 이내로 요약
4. **주의사항**: 반드시 확인해야 할 리스크

간결하게 답변하세요."""


async def analyze_stock(symbol: str, news_snippets: list[str] = None) -> str:
    """
    종목 분석 메인 함수.
    텔레그램 봇에서 사용자가 종목명/코드를 보내면 호출됨.
    """
    from news.summarizer import call_groq  # 기존 AI 폴백 체인 재사용

    if news_snippets is None:
        news_snippets = []

    # 1. 주가 데이터 수집 (blocking → 스레드풀에서 실행)
    loop = asyncio.get_event_loop()
    df = await loop.run_in_executor(None, lambda: get_ohlcv(symbol, period="3mo"))
    if df.empty:
        return f"❌ '{symbol}' 종목 데이터를 가져올 수 없어요. 종목코드(6자리)로 다시 시도해보세요."

    # 2. 기술적 지표 계산
    indicators = get_all_indicators(df)

    # 3. 종목 기본 정보
    info = await loop.run_in_executor(None, lambda: get_info(symbol))

    # 4. 분석 프롬프트 생성
    prompt = build_analysis_prompt(symbol, indicators, news_snippets, info)

    # 5. AI 분석 (기존 Groq → Gemini 폴백 체인 사용)
    try:
        from news.summarizer import call_ai
        result = await loop.run_in_executor(
            None,
            lambda: call_ai("너는 주식 분석 전문가야. 한국어로 답변해.", prompt, max_tokens=800)
        )
        return result or "❌ AI 분석 결과를 받지 못했어요."
    except Exception as e:
        logger.error("종목 분석 AI 호출 실패: %s", e)
        return "❌ 분석 중 오류가 발생했어요. 잠시 후 다시 시도해주세요."
