# stock/analyzer.py
# 국내 주식 종합 분석 — 기술적 지표와 투자자 동향 설명
# 참고: TradingAgents 멀티 에이전트 구조 (github.com/TauricResearch/TradingAgents)

import asyncio
import logging
import re
from stock.data import resolve_code, get_ohlcv, get_fundamental, get_investor_trading, get_realtime_price
from stock.indicators import get_all_indicators
from stock.overnight_technical import analyze_overnight_setup, format_overnight_card
from stock.sori_discipline import analyze_entry_discipline, format_entry_guidance

logger = logging.getLogger("sori.stock.analyzer")


def _get_learning_context() -> str:
    """과거 백테스트 학습 교훈을 프롬프트용 텍스트로 반환."""
    try:
        from stock.backtest import get_recent_learnings
        lessons = get_recent_learnings(days=7)
        return lessons if lessons else "(아직 학습 데이터 없음)"
    except Exception:
        return "(학습 데이터 조회 실패)"


def build_prompt(name: str, code: str, ind: dict, fund: dict, investor: dict, realtime: dict) -> str:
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
    change_pct = realtime.get("change_pct")
    if change_pct is None:
        change_pct = price.get("change_pct", "N/A")
    investor_unit = str(investor.get("_unit") or "주") if investor else "주"
    inv_lines = "\n".join(
        f"  - {k}: {v}{investor_unit}"
        for k, v in investor.items()
        if not str(k).startswith("_")
    ) if investor else "  - 데이터 없음"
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

한국어 본문만 작성하세요. 내부 작성 지침이나 출력 규칙은 본문에 쓰지 마세요."""


async def analyze_stock(query: str) -> str:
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
    overnight_technical = analyze_overnight_setup(
        df,
        current_price=realtime.get("price") or indicators.get("price", {}).get("current"),
    )
    entry_guidance = analyze_entry_discipline(
        df,
        {"name": name, "stock_code": code},
        current_price=realtime.get("price") or indicators.get("price", {}).get("current"),
    )

    # 4. AI 분석
    prompt = build_prompt(name, code, indicators, fund, investor, realtime)
    try:
        from utils.ai_client import AIResult, call_ai_with_status, issue_labels
        try:
            ai_result = await loop.run_in_executor(
                None,
                lambda: call_ai_with_status(
                    "너는 한국 주식 전문 애널리스트야. 한국어 본문만 답변하고 내부 작성 지침은 출력하지 마.",
                    prompt,
                    max_tokens=2500,
                    context_label=f"종목 직접 분석 · {name}",
                )
            )
        except Exception as ai_error:
            logger.warning("종목 직접 분석 AI 호출 예외 (%s): %s", name, ai_error)
            ai_result = AIResult(None, ("provider_error",))
        result = ai_result.text
        if not result:
            from telegram_bot.sender import format_ai_issue_message

            return format_ai_issue_message(
                "종목 직접 분석",
                targets=[name],
                reasons=issue_labels(ai_result.issue_codes),
                handling="AI 설명을 보내지 않고 오류 위치를 안내",
                impact="가격·기술지표 조회 결과는 변경하지 않음",
            )

        # 헤더 붙여서 반환
        header_change = realtime.get("change_pct")
        if header_change is None:
            header_change = indicators.get("price", {}).get("change_pct", "")
        header = (
            f"📊 <b>{name}</b>\n"
            f"현재가 {realtime.get('price', indicators.get('price',{}).get('current','N/A'))}원  {header_change}%\n\n"
        )
        guidance_text = format_entry_guidance(entry_guidance)
        if guidance_text:
            guidance_text += "\n\n"
        return header + guidance_text + format_overnight_card(overnight_technical) + "\n\n" + result

    except Exception as e:
        logger.error("AI 분석 실패: %s", e)
        return "❌ 분석 중 오류가 발생했어요."


def build_swing_prompt(
    stock: dict,
    ind: dict,
    fund: dict,
    investor: dict,
    overnight_technical: dict | None = None,
    entry_guidance: dict | None = None,
) -> str:
    """
    오버나이트 스윙 전용 프롬프트.
    관점: 오늘 종가에 사서 내일 아침(프장/본장)에 팔 수 있느냐.
    PER/PBR 등 장기지표는 최하단 참고용으로만.
    """
    name       = stock.get("name", "")
    code       = stock.get("stock_code", "")
    theme      = stock.get("theme", "")
    theme_diff = stock.get("theme_diff", 0)
    stock_diff = stock.get("stock_diff", 0)
    tv_str     = stock.get("trading_value_str", "N/A")
    volume     = stock.get("volume", 0)
    vr20       = stock.get("volume_ratio20", 0)
    es         = stock.get("execution_strength", 50)
    price      = stock.get("current_price") or stock.get("close_price", "N/A")
    th_hours   = stock.get("trading_hours", {})

    ma         = ind.get("ma", {})
    ma_align   = ind.get("ma_align", {})
    rsi        = ind.get("rsi", "N/A")
    bb         = ind.get("bollinger", {})
    macd       = ind.get("macd", {})
    atr        = ind.get("atr", {})
    vol        = ind.get("volume", {})
    comp       = ind.get("composite", {})
    inv_sig    = ind.get("investor_signal", {})
    investor_source = str(investor.get("_source") or "unknown") if investor else "unknown"

    overnight_card = format_overnight_card(
        overnight_technical or stock.get("overnight_technical") or {}
    )
    entry_guidance_text = format_entry_guidance(
        entry_guidance or stock.get("discipline_json") or {}
    )

    is_sanghan = stock.get("is_sanghan", False)
    catchup_gap = stock.get("catchup_gap", 0)
    bucket = stock.get("bucket", "main")
    main_selection_reason = str(stock.get("main_selection_reason") or "")
    warning_text = " / ".join(
        str(x) for x in (stock.get("risk_warnings") or []) if str(x).strip()
    )
    sb = stock.get("score_breakdown", {}) or {}
    edge_score = stock.get("overnight_edge_score", stock.get("screen_score", 0))
    legacy_score = stock.get("legacy_screen_score", sb.get("legacy_total", sb.get("total", 0)))
    mixed_v2 = sb.get("mixed_v2") if isinstance(sb.get("mixed_v2"), dict) else {}
    mixed_v2_score = stock.get("mixed_v2_score", mixed_v2.get("total"))
    edge_breakdown = stock.get("overnight_edge_breakdown") or sb.get("overnight_edge", {}).get("components", {})

    rsi_context = (
        f"※ 상한가 종목 특성: RSI 과매수({rsi})는 매도 신호가 아님. 상한가는 구조적으로 RSI가 높게 나타남. "
        f"핵심은 내일 추가 매수세가 유입될 가격·거래량·테마 모멘텀이 있느냐임."
        if is_sanghan else
        f"RSI={rsi} — 70 이상=단기 과열 주의, 50~70=상승 모멘텀 진행 중, 30 이하=반등 기대"
    )

    if is_sanghan:
        bucket_context = (
            f"⚠️ 분류: 상한가 고위험 종목 (+{stock.get('stock_diff',0):.1f}%). "
            f"오늘 이미 최대치 상승. 내일 갭상승 연속 vs 차익실현 갭다운 모두 가능. "
            f"시드 10% 이하 소액 접근만 권장."
        )
    elif str(stock.get("selection_engine") or "") == "mixed_v2":
        source_labels = stock.get("candidate_source_labels") or []
        source_text = ", ".join(str(x) for x in source_labels if str(x).strip()) or "확장 후보"
        bucket_context = (
            f"분류: 혼합형 v2 {bucket} 후보. 기존 점수와 종가베팅 방어 점수를 함께 본 후보이며, "
            f"후보 출처는 {source_text}. "
            f"주의 조건: {warning_text or '특이 경고 없음'}."
        )
    elif bucket == "main" and main_selection_reason == "fallback_best":
        bucket_context = (
            f"분류: 오늘 중심 후보. 완전 안전 통과가 아니라 후보 중 우선 확인할 종목이며, "
            f"수익 구간은 짧게 정리하는 관점이 필요함. "
            f"주의 조건: {warning_text or '특이 경고 없음'}."
        )
    else:
        bucket_context = (
            f"분류: 테마 2차 수혜주. 테마 등락 {stock.get('theme_diff',0):+.1f}% 대비 "
            f"종목 등락 {stock.get('stock_diff',0):+.1f}%. "
            f"catch-up 여지 {catchup_gap:+.1f}%p — 내일 테마 따라잡기 기대."
        )

    return f"""당신은 단기 스윙 트레이더 전문 애널리스트입니다.
분석 관점: 추천 시각 현재가에 매수 → 내일 프리마켓(08:00) 또는 본장(09:00) 시작 후 급등 시 매도.

⚠️ 작성 규칙 (반드시 준수):
- 전체 분량은 기존 상세 리포트의 절반 수준으로, 700~900자 내외로 작성.
- 각 섹션은 2~3문장 이내로 제한하고, 중복 근거 반복 금지.
- 결론/매매전략/리스크는 숫자 중심으로 짧게 제시.

## 종목: {name} ({code})
{bucket_context}

- 소속 테마: {theme} (오늘 테마 등락률 {theme_diff:+.2f}%)
- 추천 시각 현재가: {price}원 (등락률 {stock_diff:+.2f}%)
- 거래대금: {tv_str} | 거래량: {volume:,}주 (20일 평균 대비 {vr20}배)
- 체결강도(근사): {es}점 (100 초과=매수세 우위, 50=중립, 50 미만=매도세)

## 매매 가능 시간 ({th_hours.get('market','불명')}{"+ NXT" if th_hours.get('nxt') else ""})
- 마지막 매수: {th_hours.get('last_buy', '오늘 18:00')}
- 첫 매도: {th_hours.get('first_sell', '내일 08:30')}

## 복합 신호
- 종합 판단: {comp.get('action','N/A')} | 신뢰도 {comp.get('confidence','N/A')} | 스코어 {comp.get('score','N/A')}점
- 스코어 구성: {comp.get('breakdown','N/A')}
- 종가베팅 선발 점수: {edge_score}점
  (기술 {edge_breakdown.get('technical','N/A')} / 수급 {edge_breakdown.get('flow','N/A')} / 모멘텀 {edge_breakdown.get('momentum','N/A')} / 종가위치 {edge_breakdown.get('position','N/A')} / 테마 {edge_breakdown.get('theme','N/A')} / 감점 {edge_breakdown.get('penalty','N/A')})
- 혼합형 v2 점수: {mixed_v2_score if mixed_v2_score is not None else 'N/A'}점
  (기존 {legacy_score}점 ×35% + 종가베팅 {edge_score}점 ×65% - 당일 급등 감점)
- 기존 참고 점수표: 총점 {legacy_score}점
  (수급 {sb.get('flow','N/A')} / 퀀트 {sb.get('quant','N/A')} / 테마 {sb.get('theme','N/A')} / 리스크 {sb.get('risk','N/A')})

## 종가 진입 → 다음날 아침 매도 전용 4축 기술분석
{overnight_card}
{entry_guidance_text or "한 줄 판단: 지금 바로 따라붙기보다 종가 위치와 거래량을 함께 확인할 자리입니다."}

## 단기 지표 원문

[MA 이동평균 — 추세 방향]
- MA5={ma.get(5,'N/A')}원 / MA20={ma.get(20,'N/A')}원 / MA60={ma.get(60,'N/A')}원
- 배열도: {ma_align.get('label','N/A')} ({ma_align.get('score','N/A')}/{ma_align.get('max','N/A')}점)

[RSI(14) — 단기 모멘텀]
- RSI={rsi} | {rsi_context}

[볼린저밴드 — 가격 위치]
- 상단={bb.get('upper','N/A')}원 / 중심={bb.get('middle','N/A')}원 / 하단={bb.get('lower','N/A')}원
- %B={bb.get('pct_b','N/A')} | 상태: {bb.get('label','N/A')} {"| 🔥 스퀴즈(변동성 폭발 직전)" if bb.get('squeeze') else ''}

[MACD — 모멘텀 지속 여부]
- 히스토그램={macd.get('histogram','N/A')} | 추세={macd.get('trend','N/A')}
- 크로스: {macd.get('cross','없음') or '없음'}

[ATR — 손절선 계산]
- ATR(14)={atr.get('atr','N/A')}원 ({atr.get('atr_pct','N/A')}%)
- -5% 손절가: {int(price * 0.95) if isinstance(price, (int,float)) else 'N/A'}원
- ATR 타이트 손절(×1.0): {atr.get('stop_tight','N/A')}원
- ATR 표준 손절(×1.5): {atr.get('stop_normal','N/A')}원

[거래량 분석]
- 오늘 거래량: {vol.get('today','N/A'):,}주
- 5일 평균 대비: {vol.get('ratio5','N/A')}배 (1.0 미만=평균 이하, 1.0 초과=평균 이상)
- 20일 평균 대비: {vol.get('ratio20','N/A')}배
- 신호: {vol.get('label','N/A')}

[투자자 수급 — 오늘 외국인/기관 방향]
- 출처: {investor_source}
- {inv_sig.get('details','데이터 없음')}
- 수급 판정: {inv_sig.get('label','N/A')} (스코어 {inv_sig.get('score','N/A')}점)

## 과거 백테스트 학습 교훈
{_get_learning_context()}

## 리포트 작성 지침
⚠️ 종목 선정은 이미 규칙 엔진이 끝냈습니다. 추천을 승인하거나 거부하지 말고 선정 근거만 설명하세요.
⚠️ 첫 줄은 반드시 "선정 근거:"로 시작하세요.

아래 항목을 짧고 핵심만 서술하세요.

1. **선정 근거** — 규칙 점수와 핵심 수치
2. **테마 모멘텀** — 이 테마가 내일도 이어질 가능성, 테마 내 선도/후행 종목 여부
3. **단기 기술 분석** — RSI, MACD, 볼린저밴드가 말하는 단기(1~2일) 모멘텀
4. **거래량/체결강도 해석** — 오늘 수급이 내일 갭상승을 뒷받침하는지
5. **매매 전략** — 지금 바로 따라붙을 자리인지, 관심만 둘 자리인지, 전고점 돌파 확인이 필요한지, 수익이 오면 짧게 정리해야 하는지 포함
   - 진입가: 추천 시각 현재가 기준 {price}원
   - 목표가 1차 (+3%): {int(price * 1.03) if isinstance(price, (int,float)) else 'N/A'}원
   - 목표가 2차 (+5%): {int(price * 1.05) if isinstance(price, (int,float)) else 'N/A'}원
   - 손절가 (-5%): {int(price * 0.95) if isinstance(price, (int,float)) else 'N/A'}원
   - 매도 타이밍: 프리마켓 vs 본장 개장 어느 시점이 유리한지
6. **리스크 요인** — 이 설명이 틀릴 수 있는 시나리오 (테마 소멸, 차익실현, 외국인 이탈 등)

---
## 참고 — 기본 밸류에이션 (장기 관점)
- 시가총액: {stock.get('market_cap','N/A')} | PER: {stock.get('per','N/A')} | PBR: {stock.get('pbr','N/A')}
- 배당수익률: {stock.get('div','N/A')} | EPS: {stock.get('eps','N/A')}
- 52주 고가: {stock.get('high_52w','N/A')} | 52주 저가: {stock.get('low_52w','N/A')}
- 외국인지분율: {stock.get('foreign_rate','N/A')}

한국어 본문만 작성하세요. 내부 작성 지침이나 출력 규칙은 본문에 쓰지 마세요."""


async def analyze_swing(stock: dict) -> str:
    """
    오버나이트 스윙 전용 분석.
    stock: screener.py가 반환한 enrich된 종목 dict
    """
    loop = asyncio.get_event_loop()
    code = stock.get("stock_code", "")
    name = stock.get("name", code)

    def _build_swing_fallback_report(s: dict, ind: dict) -> str:
        """
        AI 실패 시에도 끊기지 않는 규칙 기반 백업 리포트.
        """
        rsi = ind.get("rsi", 50)
        overnight = s.get("overnight_technical") or {}
        overnight_verdict = overnight.get("verdict", "판단 없음")
        overnight_score = overnight.get("score", 0)
        ma_align = (ind.get("ma_align", {}) or {}).get("label", "중립")
        vol_ratio = float(s.get("volume_ratio20", 0) or 0)
        diff = float(s.get("stock_diff", 0) or 0)
        strength = float(s.get("execution_strength", 50) or 50)
        theme = s.get("theme", "N/A")
        theme_diff = float(s.get("theme_diff", 0) or 0)
        price = s.get("current_price", "N/A")
        guidance_text = format_entry_guidance(s.get("discipline_json") or {})

        reason = []
        if isinstance(rsi, (int, float)) and rsi >= 75:
            reason.append(f"RSI {rsi:.1f} 과열")
        if diff >= 15:
            reason.append(f"당일 {diff:+.1f}% 급등")
        if vol_ratio < 1.2:
            reason.append(f"거래량 {vol_ratio:.1f}배로 약함")
        if not reason and overnight_verdict in ("종가 진입 적합", "조건부 진입"):
            reason = [f"기술엔진 {overnight_score:.0f}점", str(overnight_verdict)]
        elif not reason and strength >= 110 and vol_ratio >= 2.0 and diff <= 12:
            reason = [f"체결강도 {strength:.0f}", f"거래량 {vol_ratio:.1f}배", f"당일 {diff:+.1f}%"]
        elif not reason:
            reason = ["모멘텀 혼재(확신 부족)"]

        return (
            f"선정 근거: " + ", ".join(reason[:2]) + "\n"
            + (guidance_text + "\n" if guidance_text else "")
            + f"• 4축 기술엔진: {overnight_verdict} ({overnight_score}/100)\n"
            f"• 테마 모멘텀: {theme} {theme_diff:+.1f}% / 종목 {diff:+.1f}%\n"
            f"• 기술/수급: RSI {rsi} | MA배열 {ma_align} | 체결강도 {strength:.0f} | 거래량 {vol_ratio:.1f}배\n"
            f"• 매매 기준: 진입 {price}원, 목표 +3%/+5%, 손절 -5%"
        )

    try:
        df, fund, investor = await asyncio.gather(
            loop.run_in_executor(None, lambda: get_ohlcv(code, days=90)),
            loop.run_in_executor(None, lambda: get_fundamental(code)),
            loop.run_in_executor(None, lambda: get_investor_trading(code, days=1)),
        )

        if df.empty:
            return f"❌ <b>{name}</b> 주가 데이터를 가져올 수 없어요."

        indicators = get_all_indicators(df, fund=fund, investor=investor)
        overnight_technical = analyze_overnight_setup(
            df,
            current_price=stock.get("current_price") or stock.get("close_price"),
        )
        stock["overnight_technical"] = overnight_technical
        stock["overnight_score"] = overnight_technical.get("score", 0)
        stock["overnight_verdict"] = overnight_technical.get("verdict", "")
        entry_guidance = analyze_entry_discipline(
            df,
            stock,
            current_price=stock.get("current_price") or stock.get("close_price"),
        )
        stock["discipline_json"] = entry_guidance
        stock["entry_guidance"] = entry_guidance.get("summary", "")
        stock["discipline_notes"] = entry_guidance.get("notes", [])
        prompt = build_swing_prompt(
            stock,
            indicators,
            fund,
            investor,
            overnight_technical=overnight_technical,
            entry_guidance=entry_guidance,
        )

        from utils.ai_client import AIResult, call_ai_with_status, issue_labels, record_ai_replacement
        try:
            ai_result = await loop.run_in_executor(
                None,
                lambda: call_ai_with_status(
                    "너는 단기 스윙 트레이더 전문 애널리스트야. 오버나이트 매매 관점으로 한국어 본문만 답변하고 내부 작성 지침은 출력하지 마.",
                    prompt,
                    max_tokens=700,
                    alert_on_fail=False,
                    context_label=f"15시 추천 · {name}",
                )
            )
        except Exception as ai_error:
            logger.warning("추천 설명 AI 호출 예외 (%s): %s", name, ai_error)
            ai_result = AIResult(None, ("provider_error",))
        result = ai_result.text
        if not result:
            stock["ai_explanation_issue_codes"] = list(ai_result.issue_codes)
            stock["ai_explanation_issue_labels"] = issue_labels(ai_result.issue_codes)
            record_ai_replacement(f"15시 추천 · {name}", ai_result.issue_codes)
            result = _build_swing_fallback_report(stock, indicators)
        else:
            stock.pop("ai_explanation_issue_codes", None)
            stock.pop("ai_explanation_issue_labels", None)

        th = stock.get("trading_hours", {})
        nxt_tag = " + NXT" if th.get('nxt') else ""
        guidance_text = format_entry_guidance(stock.get("discipline_json") or {})
        if guidance_text:
            guidance_text += "\n"
        header = (
            f"📈 <b>{name}</b> ({code}) [{th.get('market','불명')}{nxt_tag}]\n"
            f"테마: {stock.get('theme','N/A')} ({stock.get('theme_diff',0):+.1f}%)\n"
            f"현재가(추천 시각): {stock.get('current_price','N/A')}원 | 거래대금: {stock.get('trading_value_str','N/A')}\n"
            f"거래량: {stock.get('volume',0):,}주 (20일평균 {stock.get('volume_ratio20',0)}배)\n"
            f"체결강도: {stock.get('execution_strength',50)}"
            + (" (실체결)" if stock.get("execution_strength_source") == "trade_strength" else " (호가 기반 추정)")
            + f"\n데이터시각: {str(stock.get('snapshot_ts',''))[5:] if stock.get('snapshot_ts') else 'N/A'}\n"
            f"4축 기술엔진: {overnight_technical.get('verdict')} ({overnight_technical.get('score')}/100)\n"
            f"⏰ 매수 마감: {th.get('last_buy','')} / 매도 시작: {th.get('first_sell','')}\n\n"
            f"{guidance_text}"
        )
        return header + result

    except Exception as e:
        logger.error("swing 분석 실패 (%s): %s", code, e)
        # 최종 안전망: 예외가 나도 규칙 기반 리포트 반환
        try:
            fallback_ind = get_all_indicators(get_ohlcv(code, days=90)) if code else {}
        except Exception:
            fallback_ind = {}
        return _build_swing_fallback_report(stock, fallback_ind)
