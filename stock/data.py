# stock/data.py
# 국내 주식 데이터 수집
# 우선순위: pykrx (KRX 직접, Railway/Linux) → FinanceDataReader (fallback)
# 실시간 현재가: 네이버 금융 polling API

import logging
import requests
import pandas as pd
from datetime import datetime, timedelta
from functools import lru_cache

logger = logging.getLogger("sori.stock.data")

# pykrx 가용 여부 (Railway/Linux는 OK, 로컬 Windows numpy 충돌 시 FDR fallback)
try:
    from pykrx import stock as krx
    _PYKRX = True
    logger.info("pykrx 사용 가능")
except ImportError:
    _PYKRX = False
    logger.warning("pykrx 미설치 — FinanceDataReader fallback 사용")


# ─────────────────────────────────────────
# 종목명 → 코드 변환 (캐시)
# ─────────────────────────────────────────

@lru_cache(maxsize=1)
def _load_stock_master():
    """
    전 종목 마스터 1회 로드. 반환: (ticker_map, market_map, nxt_set)
      ticker_map — 종목명→코드
      market_map — 코드→'KOSPI'/'KOSDAQ'
      nxt_set    — NXT 거래 가능 종목코드 set (시총 상위 근사)
    """
    try:
        import FinanceDataReader as fdr
        df = fdr.StockListing("KRX-MARCAP")

        ticker_map = dict(zip(df["Name"], df["Code"]))
        market_map = dict(zip(df["Code"], df["Market"].str.replace(" GLOBAL", "")))

        # NXT 거래대상: 코스피 시총 상위 ~380 + 코스닥 시총 상위 ~420 (총 ~800)
        kospi = df[df["Market"] == "KOSPI"].nlargest(380, "Marcap")
        kosdaq = df[df["Market"].str.startswith("KOSDAQ")].nlargest(420, "Marcap")
        nxt_set = set(kospi["Code"]) | set(kosdaq["Code"])

        return ticker_map, market_map, nxt_set
    except Exception as e:
        logger.error("종목 마스터 로드 실패: %s", e)
        return {}, {}, set()


@lru_cache(maxsize=1)
def _load_ticker_map() -> dict:
    return _load_stock_master()[0]


def get_market_type(code: str) -> str:
    """종목코드 → 'KOSPI' / 'KOSDAQ' / 'UNKNOWN' 반환."""
    return _load_stock_master()[1].get(code, "UNKNOWN")


def is_nxt_eligible(code: str) -> bool:
    """NXT(넥스트레이드) 거래 가능 종목인지 (시총 기준 근사)."""
    return code in _load_stock_master()[2]


def name_to_code(name: str) -> str | None:
    """종목명 → 종목코드. 없으면 None."""
    name = name.strip()
    if name.isdigit() and len(name) == 6:
        return name  # 이미 코드
    ticker_map = _load_ticker_map()
    # 완전 일치
    if name in ticker_map:
        return ticker_map[name]
    # 부분 일치 (앞에서부터 매칭되는 첫 번째)
    for n, c in ticker_map.items():
        if name in n:
            return c
    return None


def resolve_code(query: str) -> tuple[str, str]:
    """
    사용자 입력 → (종목코드, 종목명) 반환.
    예: "삼성전자" → ("005930", "삼성전자")
        "005930"  → ("005930", "삼성전자")
    """
    query = query.strip()
    if query.isdigit() and len(query) == 6:
        code = query
        try:
            name = krx.get_market_ticker_name(code) if _PYKRX else query
        except Exception:
            name = query
        return code, name

    code = name_to_code(query)
    if code:
        return code, query
    return None, None


# ─────────────────────────────────────────
# OHLCV
# ─────────────────────────────────────────

def get_ohlcv(code: str, days: int = 90) -> pd.DataFrame:
    """
    일봉 OHLCV 반환 (최근 N일).
    컬럼: Open, High, Low, Close, Volume
    """
    end   = datetime.today()
    start = end - timedelta(days=days + 30)  # 주말/휴장 여유분

    if _PYKRX:
        try:
            df = krx.get_market_ohlcv(
                start.strftime("%Y%m%d"),
                end.strftime("%Y%m%d"),
                code
            )
            df = df.rename(columns={"시가":"Open","고가":"High","저가":"Low","종가":"Close","거래량":"Volume"})
            return df.tail(days)
        except Exception as e:
            logger.warning("pykrx OHLCV 실패 (%s): %s — FDR fallback", code, e)

    # FinanceDataReader fallback
    try:
        import FinanceDataReader as fdr
        df = fdr.DataReader(code, start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"))
        df = df[["Open","High","Low","Close","Volume"]]
        return df.tail(days)
    except Exception as e:
        logger.error("FDR OHLCV 실패 (%s): %s", code, e)
        return pd.DataFrame()


# ─────────────────────────────────────────
# 펀더멘탈 (PER, PBR, 시가총액)
# ─────────────────────────────────────────

def _get_naver_integration(code: str) -> dict:
    """네이버 모바일 통합 API — PER/PBR/EPS/시가총액/투자자 동향 원본 반환."""
    try:
        url = f"https://m.stock.naver.com/api/stock/{code}/integration"
        headers = {"User-Agent": "Mozilla/5.0"}
        res = requests.get(url, headers=headers, timeout=5)
        if res.status_code != 200:
            return {}
        return res.json()
    except Exception as e:
        logger.warning("네이버 통합 API 실패 (%s): %s", code, e)
        return {}


def get_fundamental(code: str) -> dict:
    """PER, PBR, EPS, DIV, 시가총액 반환.
    우선순위: 네이버 모바일 API → pykrx fallback
    """
    # ── 네이버 모바일 API (우선) ──────────────
    try:
        data = _get_naver_integration(code)
        infos = {item["code"]: item["value"] for item in data.get("totalInfos", [])}

        def parse_num(val: str) -> float:
            """'33.14배' → 33.14, '0.77%' → 0.77, '6,564원' → 6564"""
            if not val:
                return 0.0
            import re
            # 숫자/점/마이너스만 남기기
            cleaned = re.sub(r"[^\d.\-]", "", val.replace(",", ""))
            return float(cleaned) if cleaned else 0.0

        def parse_cap(val: str) -> int:
            """'1,271조 5,656억' → 원 단위 정수"""
            import re
            if not val:
                return 0
            jo   = re.search(r"([\d,]+)조", val)
            eok  = re.search(r"([\d,]+)억", val)
            total = 0
            if jo:
                total += int(jo.group(1).replace(",", "")) * 1_000_000_000_000
            if eok:
                total += int(eok.group(1).replace(",", "")) * 100_000_000
            return total

        per = parse_num(infos.get("per", ""))
        pbr = parse_num(infos.get("pbr", ""))
        eps = parse_num(infos.get("eps", ""))
        div = parse_num(infos.get("dividendYieldRatio", ""))
        cap = parse_cap(infos.get("marketValue", ""))

        if per or pbr:
            return {
                "per": round(per, 2),
                "pbr": round(pbr, 2),
                "eps": round(eps, 0),
                "div": round(div, 2),
                "market_cap": cap,
                "market_cap_str": f"{cap // 100_000_000:,}억원" if cap else "N/A",
            }
    except Exception as e:
        logger.warning("네이버 펀더멘탈 파싱 실패 (%s): %s", code, e)

    # ── pykrx fallback ────────────────────────
    if _PYKRX:
        today = datetime.today().strftime("%Y%m%d")
        try:
            df = krx.get_market_fundamental(today, today, code)
            if not df.empty:
                row = df.iloc[0]
                cap_df = krx.get_market_cap(today, today, code)
                cap = int(cap_df["시가총액"].iloc[0]) if not cap_df.empty else 0
                return {
                    "per": round(float(row.get("PER", 0)), 2),
                    "pbr": round(float(row.get("PBR", 0)), 2),
                    "eps": round(float(row.get("EPS", 0)), 0),
                    "div": round(float(row.get("DIV", 0)), 2),
                    "market_cap": cap,
                    "market_cap_str": f"{cap // 100_000_000:,}억원" if cap else "N/A",
                }
        except Exception as e:
            logger.warning("pykrx 펀더멘탈 실패 (%s): %s", code, e)
    return {}


# ─────────────────────────────────────────
# 투자자별 매매동향 (외국인/기관/개인)
# ─────────────────────────────────────────

def get_investor_trading_raw(code: str, days: int = 5) -> dict:
    """최근 N일 외국인/기관/개인 순매수 수량 (정수 반환).
    반환: {"foreign": int, "inst": int, "indiv": int} 또는 빈 dict
    """
    try:
        data = _get_naver_integration(code)
        trends = data.get("dealTrendInfos", [])
        if trends:
            recent = trends[:days]
            def sum_quant(key: str) -> int:
                total = 0
                for row in recent:
                    val = str(row.get(key, "0")).replace(",", "").replace("+", "")
                    try:
                        total += int(val)
                    except ValueError:
                        pass
                return total
            return {
                "foreign": sum_quant("foreignerPureBuyQuant"),
                "inst":    sum_quant("organPureBuyQuant"),
                "indiv":   sum_quant("individualPureBuyQuant"),
            }
    except Exception as e:
        logger.warning("네이버 투자자 동향 raw 실패 (%s): %s", code, e)
    return {}


def get_investor_trading(code: str, days: int = 5) -> dict:
    """최근 N일 외국인/기관/개인 순매수 수량.
    우선순위: 네이버 모바일 API → pykrx fallback
    """
    # ── 네이버 모바일 API (우선) ──────────────
    raw = get_investor_trading_raw(code, days)
    if raw:
        def fmt(v: int) -> str:
            return ("+" if v >= 0 else "") + f"{v:,}"
        return {"외국인": fmt(raw["foreign"]), "기관": fmt(raw["inst"]), "개인": fmt(raw["indiv"])}

    # ── pykrx fallback ────────────────────────
    if not _PYKRX:
        return {}
    end   = datetime.today()
    start = end - timedelta(days=days + 5)
    try:
        df = krx.get_market_trading_value_by_investor(
            start.strftime("%Y%m%d"),
            end.strftime("%Y%m%d"),
            code
        )
        if df.empty:
            return {}
        result = {}
        for col in ["외국인합계", "기관합계", "개인"]:
            if col in df.columns:
                val = int(df[col].sum())
                label = "+" + f"{val:,}" if val >= 0 else f"{val:,}"
                result[col.replace("합계", "")] = label
        return result
    except Exception as e:
        logger.warning("투자자 매매동향 실패 (%s): %s", code, e)
        return {}


# ─────────────────────────────────────────
# 실시간 현재가 (네이버 금융 polling API)
# ─────────────────────────────────────────

def get_realtime_price(code: str) -> dict:
    """네이버 금융에서 실시간 현재가 조회."""
    try:
        url = f"https://polling.finance.naver.com/api/realtime/domestic/stock/{code}"
        headers = {"User-Agent": "Mozilla/5.0"}
        res = requests.get(url, headers=headers, timeout=5)
        data = res.json().get("datas", [{}])[0]
        price     = data.get("closePrice", "N/A")
        change    = data.get("compareToPreviousClosePrice", "N/A")
        change_rt = data.get("fluctuationsRatio", "N/A")
        return {
            "price":      price,
            "change":     change,
            "change_pct": change_rt,
            "signal":     "상승" if str(change_rt).startswith("+") or (isinstance(change_rt, (int,float)) and float(change_rt) > 0) else "하락" if str(change_rt).startswith("-") or (isinstance(change_rt, (int,float)) and float(change_rt) < 0) else "보합",
        }
    except Exception as e:
        logger.warning("네이버 실시간 현재가 실패 (%s): %s", code, e)
        return {}
