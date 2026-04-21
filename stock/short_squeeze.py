# stock/short_squeeze.py
# 공매도 + 대차거래 추이 분석 → 공포 지수 + 쇼트 스퀴즈 알림

import logging
from datetime import datetime, timedelta
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.short_squeeze")


def get_short_selling_trend(code: str, days: int = 20) -> list[dict]:
    """
    ka10014 — 공매도추이요청.
    반환: [{date, close, change_pct, volume, shorts_qty, over_shorts_qty, trade_weight, shorts_amount, shorts_avg}, ...]
    """
    end_dt = datetime.today().strftime("%Y%m%d")
    start_dt = (datetime.today() - timedelta(days=days)).strftime("%Y%m%d")

    try:
        items = kw._call_all(
            "ka10014", "/api/dostk/shsa",
            {"stk_cd": code, "tm_tp": "1", "strt_dt": start_dt, "end_dt": end_dt},
            list_key="shrts_trnsn",
        )
    except Exception as e:
        logger.error("공매도 추이 조회 실패 (%s): %s", code, e)
        return []

    results = []
    for item in items:
        results.append({
            "date": item.get("dt", ""),
            "close": kw._parse_price(item.get("close_pric")),
            "change_pct": kw._parse_float(item.get("flu_rt")),
            "volume": kw._parse_int(item.get("trde_qty")),
            "shorts_qty": kw._parse_int(item.get("shrts_qty")),
            "over_shorts_qty": kw._parse_int(item.get("ovr_shrts_qty")),
            "trade_weight": kw._parse_float(item.get("trde_wght")),
            "shorts_amount": kw._parse_int(item.get("shrts_trde_prica")),
            "shorts_avg": kw._parse_price(item.get("shrts_avg_pric")),
        })
    return results


def get_securities_loan_by_stock(dt: str = None, market: str = "001") -> list[dict]:
    """
    ka90012 — 대차거래내역요청 (종목별).
    반환: [{code, name, loan_qty, repay_qty, balance_qty, balance_amt}, ...]
    """
    if not dt:
        dt = datetime.today().strftime("%Y%m%d")

    try:
        items = kw._call_all(
            "ka90012", "/api/dostk/slb",
            {"dt": dt, "mrkt_tp": market},
            list_key="dbrt_trde_prps",
        )
    except Exception as e:
        logger.error("대차거래 내역 조회 실패: %s", e)
        return []

    results = []
    for item in items:
        code = item.get("stk_cd", "").strip()
        if code:
            results.append({
                "code": code,
                "name": item.get("stk_nm", "").strip(),
                "loan_qty": kw._parse_int(item.get("dbrt_trde_cntrcnt")),
                "repay_qty": kw._parse_int(item.get("dbrt_trde_rpy")),
                "balance_qty": kw._parse_int(item.get("rmnd")),
                "balance_amt": kw._parse_int(item.get("remn_amt")),
            })
    return results


def analyze_fear_index(code: str) -> dict:
    """
    공포 지수 산출.
    - 공매도 잔고 급증 + 주가 하락 = 공포 지수 상승
    """
    shorts = get_short_selling_trend(code, days=10)
    if len(shorts) < 5:
        return {"fear_index": 50, "signal": "데이터 부족"}

    recent = shorts[-5:]
    previous = shorts[-10:-5] if len(shorts) >= 10 else shorts[:5]

    recent_shorts_avg = sum(s["shorts_qty"] for s in recent) / len(recent)
    prev_shorts_avg = sum(s["shorts_qty"] for s in previous) / len(previous)
    recent_price_avg = sum(s["close"] for s in recent) / len(recent)
    prev_price_avg = sum(s["close"] for s in previous) / len(previous)

    shorts_trend = "up" if recent_shorts_avg > prev_shorts_avg * 1.2 else "down" if recent_shorts_avg < prev_shorts_avg * 0.8 else "flat"
    price_trend = "up" if recent_price_avg > prev_price_avg * 1.02 else "down" if recent_price_avg < prev_price_avg * 0.98 else "flat"

    fear = 50
    if shorts_trend == "up":
        fear += 20
    if price_trend == "down":
        fear += 20
    if recent_shorts_avg > prev_shorts_avg * 1.5:
        fear += 10

    signal = "중립"
    if fear >= 80:
        signal = "🔴 공매도 세력 강함 (추가 하락 가능)"
    elif fear <= 30 and price_trend == "up":
        signal = "🟢 쇼트 스퀴즈 가능성 (공매도 청산 폭발)"

    return {
        "code": code,
        "fear_index": min(100, fear),
        "shorts_trend": shorts_trend,
        "price_trend": price_trend,
        "recent_shorts_avg": int(recent_shorts_avg),
        "prev_shorts_avg": int(prev_shorts_avg),
        "signal": signal,
    }


def get_short_squeeze_candidates(market: str = "001", top_n: int = 10) -> list[dict]:
    """대차거래 급증 + 공매도 감소 종목 → 쇼트 스퀴즈 후보."""
    loan_stocks = get_securities_loan_by_stock(market=market)
    if not loan_stocks:
        return []

    loan_stocks.sort(key=lambda x: x["balance_qty"], reverse=True)

    candidates = []
    for s in loan_stocks[:30]:
        code = s["code"]
        analysis = analyze_fear_index(code)
        if analysis["fear_index"] <= 40 and analysis["price_trend"] == "up":
            s.update(analysis)
            candidates.append(s)

    candidates.sort(key=lambda x: x["balance_qty"], reverse=True)
    return candidates[:top_n]
