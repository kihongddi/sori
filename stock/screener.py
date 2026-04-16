# stock/screener.py
# 오버나이트 스윙 종목 스크리너
#
# 2-Bucket 구조:
#   [메인] 테마 2차 수혜주 — 테마는 뜨겁지만 종목은 아직 덜 오른 것 (catch-up 기대)
#          조건: stock_diff < 29%, catch_up_gap(테마-종목) > 5%p, 거래량 3배↑
#   [고위험] 상한가 연속 — +29~30% 종목 별도 표시 + 경고
#          내일 갭상승 vs 차익실현 갭다운 반반, 시총 500억 이상만
#
# 정렬 기준:
#   메인: catch_up_gap(30%) + 거래대금(35%) + 거래량비율(25%) + 체결강도(10%)
#   고위험: 거래대금(50%) + 시가총액(30%) + 거래량비율(20%)
#
# 시간외 거래 가능 시간:
#   일반 종목: 장전 08:00~09:00, 장후 15:40~18:00
#   ETF/ETN:   장후 18:00~20:00 연장 가능
#   관리종목:  시간외 거래 불가

import re
import logging
from stock.data import get_ohlcv, _get_naver_integration

logger = logging.getLogger("sori.stock.screener")

MIN_TRADING_VALUE   = 5_000_000_000    # 50억 이상 (유동성 필터)
SANGHAN_THRESHOLD   = 29.0             # 상한가 기준 등락률
MIN_CATCHUP_GAP     = 3.0             # 테마-종목 최소 gap (메인 조건)
MIN_VOLUME_RATIO    = 2.0             # 20일 평균 대비 최소 거래량 배율
MIN_MARKET_CAP_SANGHAN = 50_000_000_000  # 상한가 종목 최소 시총 500억

_ETF_KEYWORDS = {"ETF", "ETN", "레버리지", "인버스", "TIGER", "KODEX", "ARIRANG", "KINDEX", "KOSEF"}


def _is_etf(name: str) -> bool:
    return any(kw in name.upper() for kw in _ETF_KEYWORDS)


def _get_trading_hours(name: str) -> dict:
    if _is_etf(name):
        return {
            "premarket_start": "08:00",
            "aftermarket_end": "20:00",
            "note": "ETF/ETN — 야간 단일가 18:00~20:00 가능",
        }
    return {
        "premarket_start": "08:00",
        "aftermarket_end": "18:00",
        "note": "시간외 단일가 장전 08:00~09:00 / 장후 15:40~18:00",
    }


def _parse_trading_value(tv_raw: str) -> int:
    """거래대금 문자열 → 원 단위 정수. '14,458백만' / '753억원' / '7,527,020만원' 모두 처리."""
    if not tv_raw:
        return 0
    tv_raw = str(tv_raw).strip()
    if "백만" in tv_raw:
        n = re.sub(r"[^\d.]", "", tv_raw.replace("백만", "").replace(",", ""))
        return int(float(n) * 1_000_000) if n else 0
    if "조" in tv_raw:
        jo  = re.search(r"([\d,]+)조",  tv_raw)
        eok = re.search(r"([\d,]+)억",  tv_raw)
        man = re.search(r"([\d,]+)만",  tv_raw)
        v   = int(jo.group(1).replace(",",""))  * 1_000_000_000_000 if jo  else 0
        v  += int(eok.group(1).replace(",","")) * 100_000_000        if eok else 0
        v  += int(man.group(1).replace(",","")) * 10_000              if man else 0
        return v
    if "억" in tv_raw:
        n = re.sub(r"[^\d.]", "", tv_raw.replace("억", "").replace(",", ""))
        return int(float(n) * 100_000_000) if n else 0
    if "만" in tv_raw:
        n = re.sub(r"[^\d.]", "", tv_raw.replace("만원","").replace("만","").replace(",",""))
        return int(float(n) * 10_000) if n else 0
    n = re.sub(r"[^\d.]", "", tv_raw.replace(",", ""))
    return int(float(n)) if n else 0


def _parse_market_cap(cap_raw: str) -> int:
    """'486억' / '1,271조 5,656억' → 원 단위 정수."""
    return _parse_trading_value(cap_raw)   # 단위 파싱 로직 동일


def _strip_num(s: str) -> float:
    cleaned = re.sub(r"[^\d.\-]", "", str(s).replace(",", ""))
    return float(cleaned) if cleaned else 0.0


def _get_buy_ratio(code: str) -> float:
    """
    네이버 호가 API에서 매수비율 계산 (실데이터).
    = 매수잔량 / (매수잔량 + 매도잔량) × 100
    100% = 완전 매수세 (상한가), 0% = 완전 매도세, 50% = 균형.
    """
    try:
        import requests
        r = requests.get(
            f"https://m.stock.naver.com/api/stock/{code}/askingPrice",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5,
        )
        if r.status_code != 200:
            return 50.0
        d = r.json()
        sell = int(str(d.get("totalSell", "0")).replace(",", "") or 0)
        buy  = int(str(d.get("totalBuy",  "0")).replace(",", "") or 0)
        total = sell + buy
        return round(buy / total * 100, 1) if total > 0 else 50.0
    except Exception:
        return 50.0


def _calc_execution_strength_fallback(row) -> float:
    """OHLCV 기반 체결강도 폴백: (종가-저가)/(고가-저가)*100."""
    try:
        h, l, c = float(row["High"]), float(row["Low"]), float(row["Close"])
        rng = h - l
        return round((c - l) / rng * 100, 1) if rng > 0 else 50.0
    except Exception:
        return 50.0


def enrich_stock(stock: dict) -> dict:
    """Naver API + OHLCV로 거래대금/거래량/체결강도/시총 보강."""
    code     = stock["stock_code"]
    enriched = dict(stock)

    # ── 네이버 통합 API ────────────────────────
    try:
        naver = _get_naver_integration(code)
        infos = {item["code"]: item["value"] for item in naver.get("totalInfos", [])}

        tv = _parse_trading_value(infos.get("accumulatedTradingValue", "0"))
        enriched["trading_value"]     = tv
        enriched["trading_value_str"] = f"{tv // 100_000_000:,}억원" if tv >= 100_000_000 else f"{tv // 10_000:,}만원"
        enriched["volume"]            = int(_strip_num(infos.get("accumulatedTradingVolume", "0")))
        enriched["current_price"]     = int(_strip_num(infos.get("lastClosePrice", "0")))
        enriched["market_cap_raw"]    = _parse_market_cap(infos.get("marketValue", "0"))
        enriched["market_cap"]        = infos.get("marketValue", "N/A")
        enriched["foreign_rate"]      = infos.get("foreignRate", "N/A")
        enriched["high_52w"]          = infos.get("highPriceOf52Weeks", "N/A")
        enriched["low_52w"]           = infos.get("lowPriceOf52Weeks", "N/A")
        enriched["per"]               = infos.get("per", "N/A")
        enriched["pbr"]               = infos.get("pbr", "N/A")
        enriched["eps"]               = infos.get("eps", "N/A")
        enriched["div"]               = infos.get("dividendYieldRatio", "N/A")
    except Exception as e:
        logger.warning("Naver enrich 실패 (%s): %s", code, e)
        enriched.setdefault("trading_value", 0)
        enriched.setdefault("volume", 0)
        enriched.setdefault("market_cap_raw", 0)

    # ── 체결강도 (네이버 호가 실데이터 우선, OHLCV 폴백) ──
    enriched["execution_strength"] = _get_buy_ratio(code)

    # ── OHLCV — 거래량비율 ────────────────────
    try:
        df = get_ohlcv(code, days=30)
        if not df.empty:
            latest = df.iloc[-1]
            # 호가 API 실패 시 OHLCV 폴백
            if enriched["execution_strength"] == 50.0:
                enriched["execution_strength"] = _calc_execution_strength_fallback(latest)
            avg20 = float(df["Volume"].iloc[-21:-1].mean()) if len(df) >= 21 else float(df["Volume"].mean())
            today_vol = float(latest["Volume"]) if float(latest["Volume"]) > 0 else float(enriched.get("volume", 0))
            enriched["volume_ratio20"] = round(today_vol / avg20, 2) if avg20 > 0 else 0
            enriched["close_price"]    = int(latest["Close"])
        else:
            enriched.setdefault("execution_strength", 50.0)
            enriched.setdefault("volume_ratio20", 0)
    except Exception as e:
        logger.warning("OHLCV enrich 실패 (%s): %s", code, e)
        enriched.setdefault("execution_strength", 50.0)
        enriched.setdefault("volume_ratio20", 0)

    # ── 상한가 여부 ──────────────────────────
    enriched["is_sanghan"] = enriched.get("stock_diff", 0) >= SANGHAN_THRESHOLD

    # ── catch-up gap (테마 등락 - 종목 등락) ─
    enriched["catchup_gap"] = round(
        enriched.get("theme_diff", 0) - enriched.get("stock_diff", 0), 2
    )

    # ── 매매 가능 시간 ───────────────────────
    enriched["trading_hours"] = _get_trading_hours(enriched.get("name", ""))

    return enriched


def screen_stocks(
    candidates: list[dict],
    min_trading_value: int = MIN_TRADING_VALUE,
    main_top_n: int = 5,
    sanghan_top_n: int = 3,
) -> dict:
    """
    2-Bucket 스크리닝.

    반환:
      {
        "main":    [...],   # 테마 2차 수혜주 (메인 추천)
        "sanghan": [...],   # 상한가 고위험 종목
      }
    """
    main_pool    = []
    sanghan_pool = []
    total = len(candidates)

    for i, stock in enumerate(candidates, 1):
        logger.info("스크리닝 중 (%d/%d): %s", i, total, stock.get("name", stock.get("stock_code")))
        e = enrich_stock(stock)

        tv  = e.get("trading_value", 0)
        vr  = e.get("volume_ratio20", 0)
        es  = e.get("execution_strength", 50)
        gap = e.get("catchup_gap", 0)
        cap = e.get("market_cap_raw", 0)

        if tv < min_trading_value:
            continue   # 유동성 부족 → 전면 제외

        if e["is_sanghan"]:
            # ── 상한가 버킷 ──────────────────
            # 시총 500억 미만 소형 상한가 → 세력 조작 위험, 제외
            if cap < MIN_MARKET_CAP_SANGHAN:
                continue
            score = (
                min(100, tv / 1_000_000_000) * 0.50 +
                min(100, cap / 10_000_000_000) * 0.30 +
                min(100, vr * 20) * 0.20
            )
            e["screen_score"] = round(score, 1)
            e["bucket"] = "sanghan"
            sanghan_pool.append(e)

        else:
            # ── 메인 버킷 (2차 수혜주) ───────
            # 거래량 2배 미만 → 아직 수급 미유입, 제외
            if vr < MIN_VOLUME_RATIO:
                continue
            score = (
                max(0, gap) * 0.30 +                   # catch-up gap: 클수록 추격 여지
                min(100, tv / 1_000_000_000) * 0.35 +  # 거래대금
                min(100, vr * 20) * 0.25 +              # 거래량 배율
                es * 0.10                                # 체결강도
            )
            e["screen_score"] = round(score, 1)
            e["bucket"] = "main"
            main_pool.append(e)

    main_pool.sort(   key=lambda x: x["screen_score"], reverse=True)
    sanghan_pool.sort(key=lambda x: x["screen_score"], reverse=True)

    return {
        "main":    main_pool[:main_top_n],
        "sanghan": sanghan_pool[:sanghan_top_n],
    }
