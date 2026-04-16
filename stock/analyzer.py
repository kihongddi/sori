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

    return f"""당신은 한국 주식 전문 애널리스트입니다. 아래 지표 데이터를 바탕으로 상세한 분석 리포트를 작성하세요.
요약하지 말고, 각 지표가 왜 그 값이 나왔는지, 그것이 매매 판단에 어떤 의미인지 전부 서술하세요.

## 종목: {name}
- 현재가: {curr_price}원 ({change_pct}%)
- 시가총액: {fund.get("market_cap_str","N/A")} | PER {fund.get("per","N/A")} | PBR {fund.get("pbr","N/A")} | 배당수익률 {fund.get("div","N/A")}%

## 복합 신호
- 종합 판단: {comp.get("action","N/A")} | 신뢰도 {comp.get("confidence","N/A")} | 스코어 {comp.get("score","N/A")}점
- 스코어 구성: {comp.get("breakdown","N/A")}

## Phase 1 — 기술적 지표 원문
[MA 이동평균]
- MA5={ma.get(5,"N/A")}원 / MA20={ma.get(20,"N/A")}원 / MA60={ma.get(60,"N/A")}원 / MA120={ma.get(120,"N/A")}원
- 배열도: {ma_align.get("label","N/A")} ({ma_align.get("score","N/A")}/{ma_align.get("max","N/A")}점)
- MA 크로스: {cross_str}

[RSI]
- RSI(14) = {rsi}
- 해석 기준: 30 이하=과매도, 70 이상=과매수, 현재={"과매수 구간" if isinstance(rsi, float) and rsi > 70 else "과매도 구간" if isinstance(rsi, float) and rsi < 30 else "중립 구간"}

[볼린저밴드]
- 상단={bb.get("upper","N/A")}원 / 중심={bb.get("middle","N/A")}원 / 하단={bb.get("lower","N/A")}원
- %B={bb.get("pct_b","N/A")} (0=하단, 0.5=중심, 1=상단) | 밴드폭={bb.get("band_width","N/A")}%
- 상태: {bb.get("label","N/A")} {"| 🔥 스퀴즈 — 변동성 폭발 직전" if bb.get("squeeze") else ""}

[ATR — 변동성 기반 손절가]
- ATR(14) = {atr.get("atr","N/A")}원 (현재가 대비 {atr.get("atr_pct","N/A")}%)
- 타이트 손절 (ATR×1.0): {atr.get("stop_tight","N/A")}원
- 표준 손절 (ATR×1.5): {atr.get("stop_normal","N/A")}원
- 여유 손절 (ATR×2.0): {atr.get("stop_wide","N/A")}원

[거래량]
- 오늘 거래량: {vol.get("today","N/A"):,}주
- 5일 평균 대비: {vol.get("ratio5","N/A")}배 (1.0=평균, 1.0 미만=평균 이하, 1.0 초과=평균 이상)
- 20일 평균 대비: {vol.get("ratio20","N/A")}배 (1.0=평균, 1.0 미만=평균 이하, 1.0 초과=평균 이상)
- 신호: {vol.get("label","N/A")}

## Phase 2 — 수급 & 팩터 원문
[MACD(12/26/9)]
- MACD선={macd.get("macd","N/A")} / 시그널선={macd.get("signal","N/A")} / 히스토그램={macd.get("histogram","N/A")}
- 추세: {macd.get("trend","N/A")} | 크로스: {macd.get("cross","없음") or "없음"}

[투자자별 수급 (최근 5일 순매수 합계)]
- {inv_sig.get("details","데이터 없음")}
- 수급 판정: {inv_sig.get("label","N/A")} (스코어 {inv_sig.get("score","N/A")}점)

[팩터 스코어 (0~100점)]
- 종합: {factor.get("composite","N/A")}점 — {factor.get("label","N/A")}
- 모멘텀(3개월 수익률 기반, 35%): {factor.get("momentum","N/A")}점
- 퀄리티(PER/배당 기반, 30%): {factor.get("quality","N/A")}점
- 밸류(PBR 기반, 20%): {factor.get("value","N/A")}점
- 저변동성(60일 표준편차 기반, 15%): {factor.get("low_vol","N/A")}점

## 관련 뉴스 (RAG)
{news_text}

## 분석 리포트 작성 지침
위 데이터를 바탕으로 아래 항목을 전부 상세히 서술하세요. 절대 요약하지 마세요.

1. **종합 판단** (매수 / 매도 / 관망) + 신뢰도
2. **추세 분석**: MA 배열도와 크로스가 현재 추세에 대해 말하는 것
3. **모멘텀 분석**: RSI, MACD, 볼린저밴드 각각의 의미와 상호 관계
4. **수급 분석**: 거래량 변화, 투자자별 순매수가 의미하는 것
5. **밸류에이션**: PER, PBR, 팩터 스코어로 본 종목의 가치 판단
6. **손절가 산정 근거**: ATR 기반 손절가를 왜 이 수준으로 잡는지 설명
7. **진입 시나리오**: 어떤 조건이 추가로 충족되면 더 확신할 수 있는지
8. **리스크 요인**: 이 판단이 틀릴 수 있는 시나리오

한국어로 작성하세요."""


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
            lambda: call_ai("너는 한국 주식 전문 애널리스트야. 한국어로 답변해.", prompt, max_tokens=2500)
        )
        if not result:
            return "❌ AI 분석 결과를 받지 못했어요."

        # 헤더 붙여서 반환
        header = f"📊 <b>{name}</b>\n현재가 {realtime.get('price', indicators.get('price',{}).get('current','N/A'))}원  {realtime.get('change_pct', indicators.get('price',{}).get('change_pct',''))}%\n\n"
        return header + result

    except Exception as e:
        logger.error("AI 분석 실패: %s", e)
        return "❌ 분석 중 오류가 발생했어요."
