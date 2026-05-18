import json

# PDF 개선안 기본 가중치
BASE_WEIGHTS = {
    "news": 25.0,
    "flow": 30.0,
    "quant": 20.0,
    "theme": 15.0,
}

NEGATIVE_KEYWORDS = {
    "유상증자", "유증", "소송", "압수수색", "적자", "부도",
    "배임", "횡령", "감사의견", "상장폐지", "회생", "파산",
}
POSITIVE_KEYWORDS = {
    "수주", "호재", "계약", "실적개선", "상향", "승인", "돌파", "흑자",
}


def normalize_weights(adaptive: dict | None = None) -> dict:
    adaptive = adaptive or {}
    weighted = {}
    for k, v in BASE_WEIGHTS.items():
        weighted[k] = v * float(adaptive.get(k, 1.0) or 1.0)
    total = sum(weighted.values()) or 90.0
    for k in weighted:
        weighted[k] = weighted[k] * 90.0 / total
    return weighted


def detect_risk_keywords(text: str) -> list[str]:
    hits = []
    for kw in NEGATIVE_KEYWORDS:
        if kw in text:
            hits.append(kw)
    return hits


def score_stock(stock: dict, news_texts: list[str], adaptive: dict | None = None) -> dict:
    """
    종목 공통 스코어 계산.
    total = 뉴스 + 수급 + 퀀트 + 테마 + 리스크패널티
    """
    w = normalize_weights(adaptive)

    pos = 0
    neg = 0
    risk_hits = 0
    for t in news_texts:
        if any(k in t for k in POSITIVE_KEYWORDS):
            pos += 1
        if any(k in t for k in NEGATIVE_KEYWORDS):
            neg += 1
            risk_hits += 1

    news_score = max(0.0, min(w["news"], w["news"] * ((pos - neg + 2) / 4.0)))

    vr = float(stock.get("volume_ratio20", 0) or 0)
    ex = float(stock.get("execution_strength", 50) or 50)
    invf = float(stock.get("inv_foreign", 0) or 0)
    invi = float(stock.get("inv_inst", 0) or 0)
    flow_raw = min(1.0, vr / 3.0) * 0.45 + min(1.0, ex / 100.0) * 0.35 + (0.2 if (invf > 0 and invi > 0) else 0.08 if (invf > 0 or invi > 0) else 0.0)
    flow_score = max(0.0, min(w["flow"], w["flow"] * flow_raw))

    overnight_score = stock.get("overnight_score")
    if overnight_score is not None:
        quant_raw = max(0.0, min(1.0, float(overnight_score or 0) / 100.0))
    else:
        rsi = float(stock.get("rsi", 50) or 50)
        above_ma5 = 1.0 if stock.get("above_ma5", True) else 0.0
        if 50 <= rsi <= 70:
            rsi_factor = 1.0
        elif 70 < rsi <= 75:
            rsi_factor = 0.65
        elif rsi < 40:
            rsi_factor = 0.55
        else:
            rsi_factor = 0.35
        quant_raw = rsi_factor * 0.7 + above_ma5 * 0.3
    quant_score = max(0.0, min(w["quant"], w["quant"] * quant_raw))

    theme_diff = float(stock.get("theme_diff", 0) or 0)
    stock_diff = float(stock.get("stock_diff", 0) or 0)
    catchup_gap = float(stock.get("catchup_gap", 0) or 0)
    # 테마 지수 등락(theme_diff)만으로 동일 테마 전 종목이 유리해지는 것을 줄임
    capped_theme_diff = min(theme_diff, 4.0)
    theme_raw = (
        min(1.0, max(0.0, capped_theme_diff / 6.0)) * 0.35
        + min(1.0, max(0.0, stock_diff / 8.0)) * 0.35
        + min(1.0, max(0.0, catchup_gap / 8.0)) * 0.30
    )
    theme_score = max(0.0, min(w["theme"], w["theme"] * theme_raw))

    risk = 0.0
    if risk_hits >= 2:
        risk -= 12
    elif risk_hits == 1:
        risk -= 6
    if float(stock.get("stock_diff", 0) or 0) >= 20:
        risk -= 3
    risk = max(-15.0, risk)

    total = round(news_score + flow_score + quant_score + theme_score + risk, 1)
    return {
        "total": total,
        "news": round(news_score, 1),
        "flow": round(flow_score, 1),
        "quant": round(quant_score, 1),
        "theme": round(theme_score, 1),
        "risk": round(risk, 1),
        "news_count": len(news_texts),
    }


def issues_to_news_texts(issues: list[str]) -> list[str]:
    return [str(x) for x in (issues or []) if str(x).strip()]
