# stock/analyzer.py
# 국내 주식 종합 분석 — 뉴스(RAG) + 기술적 지표 + 투자자 동향 → 매수/매도/관망
# 참고: TradingAgents 멀티 에이전트 구조 (github.com/TauricResearch/TradingAgents)

import asyncio
import logging
from stock.data import resolve_code, get_ohlcv, get_fundamental, get_investor_trading, get_realtime_price
from stock.indicators import get_all_indicators

logger = logging.getLogger("sori.stock.analyzer")


def build_prompt(name: str, code: str, indicators: dict, fund: dict, investor: dict, realtime: dict, news: list[str]) -> str:
    rsi   = indicators.get("rsi", "N/A")
    ma    = indicators.get("ma", {})
    vol   = indicators.get("volume", {})
    price = indicators.get("price", {})

    # 이동평균 정배열 판단
    ma_signal = "N/A"
    if ma.get(5) and ma.get(20) and ma.get(60):
        if ma[5] > ma[20] > ma[60]:
            ma_signal = "정배열 (단기 강세)"
        elif ma[5] < ma[20] < ma[60]:
            ma_signal = "역배열 (단기 약세)"
        else:
            ma_signal = "혼조"
    elif ma.get(5) and ma.get(20):
        ma_signal = "정배열" if ma[5] > ma[20] else "역배열"

    # 실시간 vs 종가 현재가
    curr_price = realtime.get("price") or price.get("current", "N/A")
    change_pct = realtime.get("change_pct") or price.get("change_pct", "N/A")

    # 투자자 동향
    inv_lines = "\n".join(f"  - {k}: {v}원" for k, v in investor.items()) if investor else "  - 데이터 없음"

    # 뉴스 RAG
    news_text = "\n".join(f"  - {n}" for n in news) if news else "  - 관련 뉴스 없음"

    return f"""당신은 한국 주식 전문 애널리스트입니다. 아래 데이터를 분석해서 매수/매도/관망을 추천하세요.

## 종목: {name} ({code})
- 현재가: {curr_price}원  ({change_pct}%)
- 시가총액: {fund.get("market_cap_str", "N/A")}
- PER: {fund.get("per", "N/A")} | PBR: {fund.get("pbr", "N/A")} | 배당률: {fund.get("div", "N/A")}%

## 기술적 지표 (최근 3개월)
- RSI(14): {rsi} {"⚠️ 과매수" if isinstance(rsi, float) and rsi > 70 else "⚠️ 과매도" if isinstance(rsi, float) and rsi < 30 else ""}
- 이동평균: MA5={ma.get(5,"N/A")} / MA20={ma.get(20,"N/A")} / MA60={ma.get(60,"N/A")} → {ma_signal}
- 거래량: {vol.get("today","N/A"):,}주 (5일 평균 대비 {vol.get("ratio","N/A")}배 — {vol.get("signal","N/A")})

## 최근 5일 투자자별 순매수
{inv_lines}

## 관련 뉴스 (RAG)
{news_text}

## 답변 형식
1. **판단**: 매수 / 매도 / 관망
2. **신뢰도**: 높음 / 중간 / 낮음
3. **핵심 근거**: 3줄 이내
4. **주의사항**: 주요 리스크

※ 간결하게, 한국어로 답변하세요."""


async def analyze_stock(query: str, news_snippets: list[str] = None) -> str:
    if news_snippets is None:
        news_snippets = []

    loop = asyncio.get_event_loop()

    # 1. 종목코드 + 종목명 확인
    code, name = await loop.run_in_executor(None, lambda: resolve_code(query))
    if not code:
        return f"❌ <b>'{query}'</b> 종목을 찾을 수 없어요.\n6자리 종목코드(예: 005930)로 다시 시도해보세요."

    # 2. 데이터 병렬 수집
    df, fund, investor, realtime = await asyncio.gather(
        loop.run_in_executor(None, lambda: get_ohlcv(code, days=90)),
        loop.run_in_executor(None, lambda: get_fundamental(code)),
        loop.run_in_executor(None, lambda: get_investor_trading(code, days=5)),
        loop.run_in_executor(None, lambda: get_realtime_price(code)),
    )

    if df.empty:
        return f"❌ <b>{name}({code})</b> 주가 데이터를 가져올 수 없어요."

    # 3. 기술적 지표 계산
    indicators = get_all_indicators(df)

    # 4. AI 분석
    prompt = build_prompt(name, code, indicators, fund, investor, realtime, news_snippets)
    try:
        from news.summarizer import call_ai
        result = await loop.run_in_executor(
            None,
            lambda: call_ai("너는 한국 주식 전문 애널리스트야. 한국어로 답변해.", prompt, max_tokens=600)
        )
        if not result:
            return "❌ AI 분석 결과를 받지 못했어요."

        # 헤더 붙여서 반환
        header = f"📊 <b>{name} ({code})</b>\n현재가 {realtime.get('price', indicators.get('price',{}).get('current','N/A'))}원  {realtime.get('change_pct', indicators.get('price',{}).get('change_pct',''))}%\n\n"
        return header + result

    except Exception as e:
        logger.error("AI 분석 실패: %s", e)
        return "❌ 분석 중 오류가 발생했어요."
