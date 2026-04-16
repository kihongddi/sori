# stock/screener.py
# 오버나이트 스윙 종목 스크리너
#
# 필터 기준 (우선순위):
#   1. 거래대금  — 유동성 확보, 다음날 갭상승 후 매도 가능
#   2. 거래량    — 평균 대비 거래량 급증 = 세력/이슈 유입
#   3. 체결강도  — 매수세 강도 (OHLCV 기반 근사값)
#   4. 당일 등락률 — 테마 내 선도 종목 여부
#
# 시간외 거래 가능 시간:
#   - 일반 종목 (KOSPI/KOSDAQ): 장전 08:00~09:00, 장후 15:40~18:00
#   - ETF/ETN/레버리지:         장후 18:00~20:00 연장 가능
#   - 관리종목/정리매매:         시간외 거래 불가

import logging
from stock.data import get_ohlcv, get_realtime_price, _get_naver_integration

logger = logging.getLogger("sori.stock.screener")

# 거래대금 최소 기준 (원)
MIN_TRADING_VALUE = 5_000_000_000   # 50억 이상 (유동성 필터)

# ETF/레버리지/인버스 키워드 — 시간외 20시까지 가능
_ETF_KEYWORDS = {"ETF", "ETN", "레버리지", "인버스", "TIGER", "KODEX", "ARIRANG", "KINDEX", "KOSEF"}


def _is_etf(name: str) -> bool:
    return any(kw in name.upper() for kw in _ETF_KEYWORDS)


def _get_trading_hours(name: str, stock_code: str) -> dict:
    """종목별 매매 가능 시간 반환."""
    if _is_etf(name):
        return {
            "premarket_start":  "08:00",
            "regular_start":    "09:00",
            "aftermarket_end":  "20:00",
            "note": "ETF/ETN — 야간 단일가 18:00~20:00 가능",
        }
    return {
        "premarket_start":  "08:00",
        "regular_start":    "09:00",
        "aftermarket_end":  "18:00",
        "note": "시간외 단일가 장전 08:00~09:00 / 장후 15:40~18:00",
    }


def _calc_execution_strength(ohlcv_row) -> float:
    """
    체결강도 근사값 계산 (OHLCV 기반).
    = (종가 - 저가) / (고가 - 저가) * 100
    100에 가까울수록 매수세 강함, 0에 가까울수록 매도세 강함.
    """
    try:
        high  = float(ohlcv_row["High"])
        low   = float(ohlcv_row["Low"])
        close = float(ohlcv_row["Close"])
        rng   = high - low
        if rng <= 0:
            return 50.0
        return round((close - low) / rng * 100, 1)
    except Exception:
        return 50.0


def enrich_stock(stock: dict) -> dict:
    """
    Naver API + OHLCV로 거래대금/거래량/체결강도 보강.
    stock: {"stock_code", "name", "theme", "theme_diff", "stock_diff", ...}
    """
    code = stock["stock_code"]
    enriched = dict(stock)

    # ── 네이버 통합 API ────────────────────────
    try:
        naver = _get_naver_integration(code)
        infos = {item["code"]: item["value"] for item in naver.get("totalInfos", [])}

        def strip_num(s: str) -> float:
            import re
            cleaned = re.sub(r"[^\d.\-]", "", str(s).replace(",", ""))
            return float(cleaned) if cleaned else 0.0

        # 거래대금 파싱 — 단위: 백만 / 만원 / 조 / 억 / 원
        import re as _re
        tv_raw = infos.get("accumulatedTradingValue", "0")
        tv = 0
        if "백만" in tv_raw:
            # "14,458백만" → 14458 * 1,000,000
            tv = int(strip_num(tv_raw.replace("백만","")) * 1_000_000)
        elif "조" in tv_raw:
            jo  = _re.search(r"([\d,]+)조", tv_raw)
            eok = _re.search(r"([\d,]+)억", tv_raw)
            man = _re.search(r"([\d,]+)만", tv_raw)
            tv  = int(jo.group(1).replace(",",""))  * 1_000_000_000_000 if jo  else 0
            tv += int(eok.group(1).replace(",","")) * 100_000_000        if eok else 0
            tv += int(man.group(1).replace(",","")) * 10_000              if man else 0
        elif "억" in tv_raw:
            tv = int(strip_num(tv_raw.replace("억","")) * 100_000_000)
        elif "만원" in tv_raw or "만" in tv_raw:
            tv = int(strip_num(tv_raw.replace("만원","").replace("만","")) * 10_000)
        else:
            tv = int(strip_num(tv_raw))

        enriched["trading_value"]  = tv
        enriched["trading_value_str"] = f"{tv // 100_000_000:,}억원" if tv >= 100_000_000 else f"{tv // 10_000:,}만원"
        enriched["volume"]         = int(strip_num(infos.get("accumulatedTradingVolume", "0")))
        enriched["current_price"]  = int(strip_num(infos.get("lastClosePrice", "0")))
        enriched["market_cap"]     = infos.get("marketValue", "N/A")
        enriched["foreign_rate"]   = infos.get("foreignRate", "N/A")
        enriched["high_52w"]       = infos.get("highPriceOf52Weeks", "N/A")
        enriched["low_52w"]        = infos.get("lowPriceOf52Weeks", "N/A")
        enriched["per"]            = infos.get("per", "N/A")
        enriched["pbr"]            = infos.get("pbr", "N/A")
        enriched["eps"]            = infos.get("eps", "N/A")
        enriched["div"]            = infos.get("dividendYieldRatio", "N/A")

    except Exception as e:
        logger.warning("Naver enrich 실패 (%s): %s", code, e)
        enriched.setdefault("trading_value", 0)
        enriched.setdefault("volume", 0)

    # ── OHLCV — 체결강도 근사 + 거래량 비율 ────
    try:
        df = get_ohlcv(code, days=30)
        if not df.empty:
            latest = df.iloc[-1]
            enriched["execution_strength"] = _calc_execution_strength(latest)
            # 20일 평균 대비 거래량 배율
            avg20 = float(df["Volume"].iloc[-21:-1].mean()) if len(df) >= 21 else float(df["Volume"].mean())
            today_vol = float(latest["Volume"]) if latest["Volume"] > 0 else enriched.get("volume", 0)
            enriched["volume_ratio20"] = round(today_vol / avg20, 2) if avg20 > 0 else 0
            enriched["close_price"]    = int(latest["Close"])
        else:
            enriched.setdefault("execution_strength", 50.0)
            enriched.setdefault("volume_ratio20", 0)
    except Exception as e:
        logger.warning("OHLCV enrich 실패 (%s): %s", code, e)
        enriched.setdefault("execution_strength", 50.0)
        enriched.setdefault("volume_ratio20", 0)

    # ── 매매 가능 시간 ───────────────────────
    enriched["trading_hours"] = _get_trading_hours(enriched.get("name", ""), code)

    return enriched


def screen_stocks(
    candidates: list[dict],
    min_trading_value: int = MIN_TRADING_VALUE,
    top_n: int = 10,
) -> list[dict]:
    """
    오버나이트 스윙 후보 종목 스크리닝 + 정렬.

    정렬 기준 (복합 점수):
      거래대금 40% + 체결강도 30% + 거래량비율 30%
    """
    results = []
    total = len(candidates)
    for i, stock in enumerate(candidates, 1):
        logger.info("종목 스크리닝 중 (%d/%d): %s", i, total, stock.get("name", stock.get("stock_code")))
        enriched = enrich_stock(stock)

        # 최소 거래대금 필터
        if enriched.get("trading_value", 0) < min_trading_value:
            continue

        # 복합 점수 계산
        tv_score  = min(100, enriched.get("trading_value", 0) / 1_000_000_000)  # 10억 당 1점, max 100
        es_score  = enriched.get("execution_strength", 50)
        vr_score  = min(100, enriched.get("volume_ratio20", 1) * 20)             # 5배 = 100점
        composite = tv_score * 0.4 + es_score * 0.3 + vr_score * 0.3
        enriched["screen_score"] = round(composite, 1)

        results.append(enriched)

    # 복합 점수 내림차순 정렬
    results.sort(key=lambda x: x["screen_score"], reverse=True)
    return results[:top_n]
