# stock/analyzer.py
# 국내 주식 종합 분석 — 뉴스(RAG) + 기술적 지표 + 투자자 동향 → 매수/매도/관망
# 참고: TradingAgents 멀티 에이전트 구조 (github.com/TauricResearch/TradingAgents)

import asyncio
import logging
from stock.data import resolve_code, get_ohlcv, get_fundamental, get_investor_trading, get_realtime_price
from stock.indicators import get_all_indicators

logger = logging.getLogger("sori.stock.analyzer")


def build_prompt(name: str, code: str, ind: dict, fund: dict, investor: dict, realtime: dict, news: list[str]) -> str:
    price    = ind.get("price", {})
    ma       = ind.get("ma", {})
    ma_align = ind.get("ma_align", {})
    cross    = ind.get("cross", {})
    rsi      = ind.get("rsi", "N/A")
    bb       = ind.get("bollinger", {})
    macd     = ind.get("macd", {})
    atr      = ind.get("atr", {})
    vol      = ind.get("volume", {})
    inv_sig  = ind.get("investor_signal", {})
    factor   = ind.get("factor", {})
    comp     = ind.get("composite", {})

    curr_price = realtime.get("price") or price.get("current", "N/A")
    change_pct = realtime.get("change_pct") or price.get("change_pct", "N/A")
    inv_lines  = "\n".join(f"  - {k}: {v}원" for k, v in investor.items()) if investor else "  - 데이터 없음"
    news_text  = "\n".join(f"  - {n}" for n in news) if news else "  - 관련 뉴스 없음"

    cross_str  = f"{cross.get('type','없음')} ({cross.get('days_ago','-')}일 전)" if cross.get('type') else "없음"
    bb_str     = f"%B={bb.get('pct_b','N/A')} | {bb.get('label','N/A')}" + (" 🔥스퀴즈" if bb.get("squeeze") else "")
    macd_str   = f"히스토그램 {macd.get('histogram','N/A')} | {macd.get('trend','N/A')}" + (f" → {macd.get('cross','')}" if macd.get('cross') else "")

    return f"""당신은 한국 주식 전문 애널리스트입니다. 아래 Phase 1+2 지표를 분석해서 매수/매도/관망을 추천하세요.

## 종목: {name}
- 현재가: {curr_price}원 ({change_pct}%)
- 시가총액: {fund.get("market_cap_str","N/A")} | PER {fund.get("per","N/A")} | PBR {fund.get("pbr","N/A")} | 배당 {fund.get("div","N/A")}%

## 복합 신호 (Phase 1+2)
- 📊 종합 판단: {comp.get("action","N/A")} | 신뢰도 {comp.get("confidence","N/A")} | 스코어 {comp.get("score","N/A")}점
- 🔍 근거: {comp.get("breakdown","N/A")}

## Phase 1 — 기술적 지표
- MA 배열도: {ma_align.get("label","N/A")} ({ma_align.get("score","N/A")}/{ma_align.get("max","N/A")}점) | MA5={ma.get(5,"N/A")} / MA20={ma.get(20,"N/A")} / MA60={ma.get(60,"N/A")} / MA120={ma.get(120,"N/A")}
- MA 크로스: {cross_str}
- RSI(14): {rsi} {"→ 과매수" if isinstance(rsi, float) and rsi > 70 else "→ 과매도 반등" if isinstance(rsi, float) and rsi < 30 else ""}
- 볼린저밴드: {bb_str}
- 거래량: {vol.get("today","N/A"):,}주 (5일평균 {vol.get("ratio5","N/A")}배 — {vol.get("label","N/A")})
- ATR 손절가: {atr.get("stop_normal","N/A")}원 (ATR {atr.get("atr","N/A")}원×1.5)

## Phase 2 — 수급 & 팩터
- MACD: {macd_str}
- 투자자 수급: {inv_sig.get("label","N/A")} | {inv_sig.get("details","N/A")}
- 팩터 스코어: {factor.get("composite","N/A")}점 — {factor.get("label","N/A")}
  (모멘텀 {factor.get("momentum","N/A")} / 퀄리티 {factor.get("quality","N/A")} / 밸류 {factor.get("value","N/A")} / 저변동성 {factor.get("low_vol","N/A")})

## 관련 뉴스
{news_text}

## 답변 형식
1. **판단**: 매수 / 매도 / 관망
2. **신뢰도**: 높음 / 중간 / 낮음
3. **근거**: 핵심 지표 3가지 중심으로
4. **손절가**: {atr.get("stop_normal","N/A")}원
5. **리스크**: 한 줄

한국어로만, 간결하게 답변하세요."""


async def analyze_stock(query: str, news_snippets: list[str] = None) -> str:
    if news_snippets is None:
        news_snippets = []

    loop = asyncio.get_event_loop()

    # 1. 종목코드 + 종목명 확인
    code, name = await loop.run_in_executor(None, lambda: resolve_code(query))
    if not code:
        return f"❌ <b>'{query}'</b> 종목을 찾을 수 없어요.\n정확한 종목명으로 다시 입력해주세요. (예: 삼성전자, LG에너지솔루션)"

    # 2. 데이터 병렬 수집
    df, fund, investor, realtime = await asyncio.gather(
        loop.run_in_executor(None, lambda: get_ohlcv(code, days=90)),
        loop.run_in_executor(None, lambda: get_fundamental(code)),
        loop.run_in_executor(None, lambda: get_investor_trading(code, days=5)),
        loop.run_in_executor(None, lambda: get_realtime_price(code)),
    )

    if df.empty:
        return f"❌ <b>{name}</b> 주가 데이터를 가져올 수 없어요."

    # 3. 기술적 지표 계산 (fund + investor 함께 전달 → Phase 2 팩터/수급 반영)
    indicators = get_all_indicators(df, fund=fund, investor=investor)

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
        header = f"📊 <b>{name}</b>\n현재가 {realtime.get('price', indicators.get('price',{}).get('current','N/A'))}원  {realtime.get('change_pct', indicators.get('price',{}).get('change_pct',''))}%\n\n"
        return header + result

    except Exception as e:
        logger.error("AI 분석 실패: %s", e)
        return "❌ 분석 중 오류가 발생했어요."
