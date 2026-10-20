# stock/data.py
# 국내 주식 데이터 수집 — 토스 Open API 우선 + 기존 소스 fallback
#
# 토스 API 우선, 실패 시 키움/기존 소스(pykrx/FDR/네이버) fallback
# 외부 인터페이스(함수명/반환값) 유지 → analyzer.py, backtest.py, screener.py 호환

import logging
import os
import re
import requests
import pandas as pd
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo
import time

from config import SORI_BROKER

logger = logging.getLogger("sori.stock.data")
_TTL_SHORT = 60.0
_ohlcv_cache: dict[tuple[str, int], tuple[float, pd.DataFrame]] = {}
_fund_cache: dict[str, tuple[float, dict]] = {}
_investor_cache: dict[tuple[str, int], tuple[float, dict]] = {}

try:
    from stock import toss_api as toss
    _TOSS = toss.is_configured()
    _TOSS_FIRST = _TOSS and SORI_BROKER != "kiwoom"
    if _TOSS_FIRST:
        logger.info("토스증권 Open API 우선 사용")
except ImportError:
    toss = None
    _TOSS = False
    _TOSS_FIRST = False


def _ttl_short() -> float:
    try:
        return max(1.0, float(os.environ.get("SORI_OHLCV_CACHE_TTL_SEC", _TTL_SHORT)))
    except Exception:
        return _TTL_SHORT

# 키움 API 가용 여부
try:
    from stock import kiwoom_api as kw
    _KIWOOM = kw.is_configured()
    if _KIWOOM:
        logger.info("키움 REST API 사용")
    else:
        logger.info("키움 REST API 미설정 — 기존 소스 fallback")
except ImportError:
    _KIWOOM = False
    logger.warning("키움 API 미설정 — 기존 소스 fallback")

# pykrx 가용 여부 (fallback)
try:
    from pykrx import stock as krx
    _PYKRX = True
except ImportError:
    _PYKRX = False


# ─────────────────────────────────────────
# 종목명 → 코드 변환
# ─────────────────────────────────────────

@lru_cache(maxsize=1)
def _load_stock_master():
    """
    전 종목 마스터 1회 로드. 반환: (ticker_map, market_map, nxt_set)
    키움 API 우선, FDR fallback.
    """
    if _KIWOOM:
        try:
            master = kw.get_stock_master()
            ticker_map = {info["name"]: code for code, info in master.items()}
            market_map = {}
            for code, info in master.items():
                m = info.get("market", "")
                if "코스피" in m:
                    market_map[code] = "KOSPI"
                elif "코스닥" in m:
                    market_map[code] = "KOSDAQ"
                else:
                    market_map[code] = m

            # 키움 원본 nxtEnable 사용 (근사치 대신 정식 플래그)
            nxt_set = {code for code, info in master.items() if bool(info.get("nxt_enable"))}

            return ticker_map, market_map, nxt_set
        except Exception as e:
            logger.warning("키움 종목마스터 실패: %s — FDR fallback", e)

    # FDR fallback
    try:
        import FinanceDataReader as fdr
        df = fdr.StockListing("KRX-MARCAP")
        ticker_map = dict(zip(df["Name"], df["Code"]))
        market_map = dict(zip(df["Code"], df["Market"].str.replace(" GLOBAL", "")))
        kospi = df[df["Market"] == "KOSPI"].nlargest(380, "Marcap")
        kosdaq = df[df["Market"].str.startswith("KOSDAQ")].nlargest(420, "Marcap")
        nxt_set = set(kospi["Code"]) | set(kosdaq["Code"])
        return ticker_map, market_map, nxt_set
    except Exception as e:
        logger.error("종목 마스터 로드 실패: %s", e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert("data._load_ticker_master 최종 실패", e, traceback.format_exc())
        except Exception:
            pass
        return {}, {}, set()


@lru_cache(maxsize=1)
def _load_ticker_map() -> dict:
    return _load_stock_master()[0]


def get_market_type(code: str) -> str:
    """종목코드 → 'KOSPI' / 'KOSDAQ' / 'UNKNOWN' 반환."""
    code6 = _norm_stk_cd(code)
    if _TOSS_FIRST and code6:
        try:
            info = toss.get_stock_info(code6)
            raw = str(
                info.get("market")
                or info.get("exchange")
                or info.get("marketType")
                or info.get("stockMarket")
                or ""
            ).upper()
            if "KOSPI" in raw or "KSE" in raw:
                return "KOSPI"
            if "KOSDAQ" in raw or "KQ" in raw:
                return "KOSDAQ"
            if raw:
                return raw
        except Exception as e:
            logger.debug("토스 종목 시장 조회 실패 (%s): %s", code6, e)
    return _load_stock_master()[1].get(code6, "UNKNOWN")


def _coerce_bool_flag(value) -> bool | None:
    """API boolean-like 값을 안전하게 bool/None으로 정규화한다."""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"true", "1", "y", "yes", "on", "가능", "지원"}:
        return True
    if text in {"false", "0", "n", "no", "off", "불가", "미지원"}:
        return False
    return None


def _toss_nxt_flag(info: dict) -> bool | None:
    """Toss 종목 응답에서 NXT 지원 여부를 추출한다."""
    if not isinstance(info, dict):
        return None
    for key in (
        "nxt",
        "isNxt",
        "nxtSupported",
        "isNxtSupported",
        "nxtEnabled",
        "nxtTradable",
    ):
        if key in info:
            flag = _coerce_bool_flag(info.get(key))
            if flag is not None:
                return flag

    for detail_key in (
        "koreanMarketDetail",
        "marketDetail",
        "marketDetails",
        "domesticMarketDetail",
    ):
        detail = info.get(detail_key)
        if not isinstance(detail, dict):
            continue
        for key in ("nxtSupported", "isNxtSupported", "nxtEnabled", "nxtTradable"):
            if key in detail:
                flag = _coerce_bool_flag(detail.get(key))
                if flag is not None:
                    return flag
    return None


def is_nxt_eligible(code: str) -> bool:
    """NXT(넥스트레이드) 거래 가능 종목인지."""
    code6 = _norm_stk_cd(code)
    if _TOSS_FIRST and code6:
        try:
            info = toss.get_stock_info(code6)
            flag = _toss_nxt_flag(info)
            if flag is not None:
                return flag
            markets = (
                info.get("markets")
                or info.get("availableMarkets")
                or info.get("tradingMarkets")
                or info.get("sessions")
            )
            if isinstance(markets, str):
                return "NXT" in markets.upper()
            if isinstance(markets, list) and markets:
                return any("NXT" in str(x).upper() for x in markets)
        except Exception as e:
            logger.debug("토스 NXT 여부 조회 실패 (%s): %s", code6, e)
    return code6 in _load_stock_master()[2]


def name_to_code(name: str) -> str | None:
    """종목명 → 종목코드. 없으면 None."""
    name = name.strip()
    if name.isdigit() and len(name) == 6:
        return name
    ticker_map = _load_ticker_map()
    if name in ticker_map:
        return ticker_map[name]
    # 영문 대소문자 차이 보정 (예: sk이터닉스 -> SK이터닉스)
    lowered = name.lower()
    for n, c in ticker_map.items():
        if n.lower() == lowered:
            return c
    for n, c in ticker_map.items():
        if lowered in n.lower():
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
        if _TOSS_FIRST:
            try:
                name = toss.code_to_name(code)
                if name and name != code:
                    return code, name
            except Exception as e:
                logger.debug("토스 종목명 조회 실패 (%s): %s", code, e)
        if _KIWOOM:
            name = kw.code_to_name(code)
            if name != code:
                return code, name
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
    code6 = _norm_stk_cd(code)
    ck = (code6, days)
    now = time.time()
    cached = _ohlcv_cache.get(ck)
    if cached and now - cached[0] < _ttl_short():
        return cached[1].copy()

    # 토스 API 우선 (워크포워드 대량 일봉: SORI_WALKFORWARD_OHLCV=pykrx 로 외부 API 스킵 가능)
    if _TOSS_FIRST and os.environ.get("SORI_WALKFORWARD_OHLCV") != "pykrx":
        try:
            df = toss.get_ohlcv_df(code6, days)
            if df is not None and not df.empty:
                _ohlcv_cache[ck] = (now, df.copy())
                return df
        except Exception as e:
            logger.warning("토스 OHLCV 실패 (%s): %s — fallback", code6, e)

    # 키움 API fallback
    if _KIWOOM and os.environ.get("SORI_WALKFORWARD_OHLCV") != "pykrx":
        try:
            df = kw.get_ohlcv_df(code6, days)
            if not df.empty:
                _ohlcv_cache[ck] = (now, df.copy())
                return df
        except Exception as e:
            logger.warning("키움 OHLCV 실패 (%s): %s — fallback", code6, e)

    # pykrx fallback
    end = datetime.today()
    start = end - timedelta(days=days + 30)

    if _PYKRX:
        try:
            df = krx.get_market_ohlcv(
                start.strftime("%Y%m%d"),
                end.strftime("%Y%m%d"),
                code6
            )
            df = df.rename(columns={"시가": "Open", "고가": "High", "저가": "Low", "종가": "Close", "거래량": "Volume"})
            if not {"Open", "High", "Low", "Close", "Volume"}.issubset(df.columns):
                logger.warning("pykrx OHLCV 컬럼 비정상 (%s): %s", code6, list(df.columns))
                df = pd.DataFrame()
            out = df.tail(days)
            _ohlcv_cache[ck] = (now, out.copy())
            return out
        except Exception as e:
            logger.warning("pykrx OHLCV 실패 (%s): %s — FDR fallback", code6, e)

    # FDR fallback
    try:
        import FinanceDataReader as fdr
        df = fdr.DataReader(code6, start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"))
        if df is None or df.empty:
            return pd.DataFrame()
        # FDR 소스별 컬럼 케이스/명칭 차이 방어
        col_map = {str(c).lower(): c for c in df.columns}
        if {"open", "high", "low", "close", "volume"}.issubset(col_map.keys()):
            df = df[
                [
                    col_map["open"],
                    col_map["high"],
                    col_map["low"],
                    col_map["close"],
                    col_map["volume"],
                ]
            ].rename(
                columns={
                    col_map["open"]: "Open",
                    col_map["high"]: "High",
                    col_map["low"]: "Low",
                    col_map["close"]: "Close",
                    col_map["volume"]: "Volume",
                }
            )
        else:
            df = df.rename(columns={"시가": "Open", "고가": "High", "저가": "Low", "종가": "Close", "거래량": "Volume"})
            if not {"Open", "High", "Low", "Close", "Volume"}.issubset(df.columns):
                logger.warning("FDR OHLCV 컬럼 비정상 (%s): %s", code6, list(df.columns))
                return pd.DataFrame()
        out = df.tail(days)
        _ohlcv_cache[ck] = (now, out.copy())
        return out
    except Exception as e:
        logger.error("FDR OHLCV 실패 (%s): %s", code6, e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"data.get_ohlcv 최종 실패 ({code6})", e, traceback.format_exc())
        except Exception:
            pass
        return pd.DataFrame()


def get_ohlcv_as_of(code: str, as_of: date, *, lookback: int = 120) -> pd.DataFrame:
    """
    as_of(포함) 이전 거래일까지만 남긴 일봉. as_of 당일 봉이 없으면 마지막 봉은 as_of 이전 종가 기준.
    walk-forward 시뮬에서 '그날 장 마감 시점'까지의 데이터만 쓰기 위함.
    """
    code6 = _norm_stk_cd(code)
    today = datetime.now().date()
    days_to_as_of = max(0, (today - as_of).days)
    requested_days = max(lookback + 250, days_to_as_of + lookback + 45)
    try:
        max_days = max(400, int(os.environ.get("SORI_OHLCV_ASOF_MAX_DAYS", "900")))
    except Exception:
        max_days = 900
    df = get_ohlcv(code6, days=min(requested_days, max_days))
    if df is None or df.empty:
        return pd.DataFrame()

    def _row_date(ts) -> date:
        t = pd.Timestamp(ts)
        return t.date()

    mask = [not pd.isna(pd.Timestamp(ts)) and _row_date(ts) <= as_of for ts in df.index]
    out = df.loc[mask]
    if out.empty:
        return out
    return out.tail(lookback)


def _norm_stk_cd(code: str) -> str:
    c = (code or "").strip()
    if "_" in c:
        c = c.split("_")[0]
    return c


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
    """PER, PBR, EPS, DIV, 시가총액 반환."""
    now = time.time()
    cached = _fund_cache.get(code)
    if cached and now - cached[0] < _TTL_SHORT:
        return dict(cached[1])

    # 키움 API 우선
    if _KIWOOM:
        try:
            result = kw.get_fundamental(code)
            if result.get("per") or result.get("pbr"):
                _fund_cache[code] = (now, dict(result))
                return result
        except Exception as e:
            logger.warning("키움 펀더멘탈 실패 (%s): %s — fallback", code, e)

    # 네이버 fallback
    try:
        import re
        data = _get_naver_integration(code)
        infos = {item["code"]: item["value"] for item in data.get("totalInfos", [])}

        def parse_num(val: str) -> float:
            if not val:
                return 0.0
            cleaned = re.sub(r"[^\d.\-]", "", val.replace(",", ""))
            return float(cleaned) if cleaned else 0.0

        def parse_cap(val: str) -> int:
            if not val:
                return 0
            jo = re.search(r"([\d,]+)조", val)
            eok = re.search(r"([\d,]+)억", val)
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
            out = {
                "per": round(per, 2),
                "pbr": round(pbr, 2),
                "eps": round(eps, 0),
                "div": round(div, 2),
                "market_cap": cap,
                "market_cap_str": f"{cap // 100_000_000:,}억원" if cap else "N/A",
            }
            _fund_cache[code] = (now, dict(out))
            return out
    except Exception as e:
        logger.warning("네이버 펀더멘탈 파싱 실패 (%s): %s", code, e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"data.get_fundamental 최종 실패 ({code})", e, traceback.format_exc())
        except Exception:
            pass

    return {}


# ─────────────────────────────────────────
# 투자자별 매매동향 (외국인/기관/개인)
# ─────────────────────────────────────────

def _parse_naver_trend_int(value: object) -> int:
    val = str(value or "0").replace(",", "").replace("+", "").strip()
    try:
        return int(val)
    except ValueError:
        return 0


def _get_naver_investor_trading_raw(code: str, days: int = 5) -> tuple[dict, str]:
    """네이버 dealTrendInfos 기준 최근 N거래일 순매수 수량과 최신 일자를 반환."""
    data = _get_naver_integration(code)
    trends = data.get("dealTrendInfos", [])
    if not trends:
        return {}, ""

    recent = trends[:days]
    out = {
        "foreign": sum(_parse_naver_trend_int(row.get("foreignerPureBuyQuant")) for row in recent),
        "inst": sum(_parse_naver_trend_int(row.get("organPureBuyQuant")) for row in recent),
        "indiv": sum(_parse_naver_trend_int(row.get("individualPureBuyQuant")) for row in recent),
        "source": "naver",
    }
    latest = str(
        trends[0].get("bizdate")
        or trends[0].get("localTradedAt")
        or trends[0].get("date")
        or ""
    ).replace("-", "")[:8]
    return out, latest


def get_investor_trading_raw(code: str, days: int = 5) -> dict:
    """최근 N일 외국인/기관/개인 순매수 수량 (정수 반환).
    반환: {"foreign": int, "inst": int, "indiv": int} 또는 빈 dict
    """
    code = _norm_stk_cd(code)
    if not code:
        return {}
    ck = (code, days)
    now = time.time()
    cached = _investor_cache.get(ck)
    if cached and now - cached[0] < _TTL_SHORT and (
        days != 1 or cached[1].get("date") == datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()
    ):
        return dict(cached[1])

    if days == 1:
        today = datetime.now(ZoneInfo("Asia/Seoul")).date()
        from stock import toss_api
        providers = []
        if toss_api.is_configured():
            providers.append(toss_api.get_daily_investor_trading)
        if _KIWOOM:
            providers.append(kw.get_daily_investor_trading)
        for fetch in providers:
            try:
                result = fetch(code, today)
                if (result.get("date") == today.isoformat()
                        and result.get("unit") == "주" and result.get("period_days") == 1
                        and any(result.get(k) is not None for k in ("foreign", "inst", "indiv"))):
                    _investor_cache[ck] = (now, dict(result))
                    return result
            except Exception as error:
                from telegram_bot.sender import send_error_alert
                send_error_alert("당일 수급 조회", error)
        return {}



    # 당일 수급은 키움 장마감후 TR보다 네이버가 먼저 반영되는 경우가 있어 최신 일자면 우선 사용한다.
    naver_out: dict = {}
    naver_latest = ""
    try:
        naver_out, naver_latest = _get_naver_investor_trading_raw(code, days)
        today_ymd = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d")
        if naver_out and naver_latest == today_ymd:
            _investor_cache[ck] = (now, dict(naver_out))
            return naver_out
    except Exception as e:
        logger.warning("네이버 투자자 동향 raw 실패 (%s): %s", code, e)

    # 키움 API 우선. 단, ka10066은 장마감후 데이터라 장중/마감 직후에는 전 거래일 값일 수 있다.
    if _KIWOOM:
        try:
            result = kw.get_investor_trading(code)
            if result.get("foreign") or result.get("inst") or result.get("indiv"):
                _investor_cache[ck] = (now, dict(result))
                return result
        except Exception as e:
            logger.warning("키움 투자자동향 실패 (%s): %s — fallback", code, e)

    # 네이버 fallback
    try:
        if naver_out:
            _investor_cache[ck] = (now, dict(naver_out))
            return naver_out
    except Exception as e:
        logger.warning("네이버 투자자 동향 raw fallback 실패 (%s): %s", code, e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"data.get_investor_trading_raw 최종 실패 ({code})", e, traceback.format_exc())
        except Exception:
            pass
    return {}


def get_investor_trading(code: str, days: int = 5) -> dict:
    """최근 N일 외국인/기관/개인 순매수 수량 (문자열 포맷)."""
    raw = get_investor_trading_raw(code, days)
    if raw:
        def fmt(v: int | None) -> str:
            if v is None:
                return "미확인"
            return ("+" if v >= 0 else "") + f"{v:,}"
        return {
            "외국인": fmt(raw["foreign"]),
            "기관": fmt(raw["inst"]),
            "개인": fmt(raw["indiv"]),
            "_unit": "주",
            "_source": raw.get("source", ""),
        }

    # pykrx fallback
    if not _PYKRX:
        return {}
    end = datetime.today()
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
        if result:
            result["_unit"] = "원"
        return result
    except Exception as e:
        logger.warning("투자자 매매동향 실패 (%s): %s", code, e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"data.get_investor_trading 실패 ({code})", e, traceback.format_exc())
        except Exception:
            pass
        return {}


# ─────────────────────────────────────────
# 실시간 현재가
# ─────────────────────────────────────────


def _extract_ymd_hhmm(time_str: str | None) -> tuple[str | None, int | None]:
    s = str(time_str or "").strip()
    if "T" in s:
        try:
            ts = pd.Timestamp(s)
            return ts.strftime("%Y%m%d"), ts.hour * 100 + ts.minute
        except Exception:
            pass
    if len(s) >= 12 and s.isdigit():
        try:
            return s[:8], int(s[8:10]) * 100 + int(s[10:12])
        except Exception:
            return None, None
    if len(s) >= 4 and s.isdigit():
        try:
            return None, int(s[:2]) * 100 + int(s[2:4])
        except Exception:
            return None, None
    return None, None


def get_price_at_kst_hhmm(code: str, target_dt: datetime) -> int | None:
    """지정 KST 시각의 직전 1분봉 종가(예: 15:00) 조회."""
    code6 = _norm_stk_cd(code)
    if not code6:
        return None
    if _TOSS_FIRST:
        try:
            rows = toss.get_minute_chart_for_date(code6, target_dt.date())
            target_hhmm = target_dt.hour * 100 + target_dt.minute
            best_hhmm = -1
            best_price = None
            for item in rows or []:
                ymd, hhmm = _extract_ymd_hhmm(item.get("time"))
                if hhmm is None or hhmm > target_hhmm:
                    continue
                close = int(float(item.get("close") or 0))
                if close <= 0:
                    continue
                if hhmm >= best_hhmm:
                    best_hhmm = hhmm
                    best_price = close
            if best_price:
                return best_price
        except Exception as e:
            logger.warning("토스 HHMM 가격 조회 실패 (%s): %s — fallback", code6, e)
    if not _KIWOOM:
        return None
    try:
        base_dt = target_dt.strftime("%Y%m%d")
        target_hhmm = target_dt.hour * 100 + target_dt.minute
        rows = kw.get_minute_chart(code6, min_unit="1", base_dt=base_dt)
        best_hhmm = -1
        best_price = None
        for item in rows or []:
            ymd, hhmm = _extract_ymd_hhmm(item.get("time"))
            if hhmm is None:
                continue
            if ymd and ymd != base_dt:
                continue
            if hhmm > target_hhmm:
                continue
            close = int(item.get("close") or 0)
            if close <= 0:
                continue
            if hhmm >= best_hhmm:
                best_hhmm = hhmm
                best_price = close
        return best_price
    except Exception as e:
        logger.warning("HHMM 가격 조회 실패 (%s): %s", code6, e)
        return None


def refresh_stock_price_snapshot_for_dispatch(stock: dict, lock_dt: datetime | None = None) -> None:
    """
    추천 직전 현재가 스냅샷 갱신.
    - lock_dt가 있으면 해당 시각(요구: 15:00) 분봉 가격을 우선 잠근다.
    - 실패 시 기존 실시간 현재가로 폴백.
    """
    code = str(stock.get("stock_code") or "").strip()
    if not code:
        return

    if lock_dt is not None:
        p_lock = get_price_at_kst_hhmm(code, lock_dt)
        if p_lock and p_lock > 0:
            stock["current_price"] = int(p_lock)
            stock["price_source"] = f"minute_{lock_dt.strftime('%H:%M')}"
            stock["snapshot_ts"] = lock_dt.strftime("%Y-%m-%d %H:%M:%S")
            return

    try:
        rt = get_realtime_price(code)
    except Exception:
        return
    p = rt.get("price")
    try:
        if p is None or float(p) <= 0:
            return
    except (ValueError, TypeError):
        return
    if p is not None:
        try:
            pi = int(p)
            if pi > 0:
                stock["current_price"] = pi
                stock["price_source"] = "realtime_dispatch"
        except (TypeError, ValueError):
            pass
    cp = rt.get("change_pct")
    if cp is not None:
        try:
            stock["stock_diff"] = float(cp)
        except (TypeError, ValueError):
            pass
    vol = rt.get("volume")
    if vol is not None:
        try:
            vi = int(vol)
            if vi > 0:
                stock["volume"] = vi
                stock["volume_source"] = "realtime_dispatch"
        except (TypeError, ValueError):
            pass
    st = rt.get("strength")
    if st is not None and isinstance(st, (int, float)) and float(st) > 0:
        stock["execution_strength"] = round(float(st), 1)
        stock["execution_strength_source"] = "trade_strength"
    stock["snapshot_ts"] = datetime.now(ZoneInfo("Asia/Seoul")).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def get_realtime_price(code: str) -> dict:
    """실시간 현재가 조회. 키움 통합코드(예: 042660_AL)는 KRX 6자리로 정규화한다."""
    code6 = _norm_stk_cd(code)
    if not code6:
        return {}
    raw = (str(code) or "").strip()
    if raw and raw != code6:
        logger.debug("get_realtime_price: %s → %s (KRX 6자리)", code, code6)

    # 키움 API 우선 (본장 6자리 — 네이버/사용자 HTS 가격과 일치)
    if _TOSS_FIRST:
        try:
            result = toss.get_current_price(code6)
            if result.get("price"):
                return result
        except Exception as e:
            logger.warning("토스 현재가 실패 (%s): %s — fallback", code6, e)

    # 키움 API fallback (본장 6자리 — 네이버/사용자 HTS 가격과 일치)
    if _KIWOOM:
        try:
            result = kw.get_current_price(code6)
            if result.get("price"):
                return result
        except Exception as e:
            logger.warning("키움 현재가 실패 (%s): %s — fallback", code6, e)

    # 네이버 fallback
    try:
        url = f"https://polling.finance.naver.com/api/realtime/domestic/stock/{code6}"
        headers = {"User-Agent": "Mozilla/5.0"}
        res = requests.get(url, headers=headers, timeout=5)
        data = res.json().get("datas", [{}])[0]

        def _to_float(val):
            try:
                return float(val)
            except (ValueError, TypeError):
                return None

        price_f = _to_float(data.get("closePrice"))
        change_f = _to_float(data.get("compareToPreviousClosePrice"))
        change_rt_f = _to_float(data.get("fluctuationsRatio"))

        return {
            "price": int(price_f) if price_f is not None else None,
            "change": int(change_f) if change_f is not None else None,
            "change_pct": change_rt_f,
            "signal": "상승" if change_rt_f and change_rt_f > 0 else "하락" if change_rt_f and change_rt_f < 0 else "보합",
        }
    except Exception as e:
        logger.warning("네이버 실시간 현재가 실패 (%s): %s", code6, e)

    # ── 장마감 종가 fallback ─────────────────
    try:
        df = get_ohlcv(code6, days=1)
        if not df.empty:
            close = int(df["Close"].iloc[-1])
            return {
                "price": close,
                "change": 0,
                "change_pct": 0.0,
                "signal": "보합",
            }
    except Exception as e2:
        logger.warning("OHLCV 종가 fallback 실패 (%s): %s", code6, e2)

    # 최종 실패 알림
    try:
        import traceback
        from telegram_bot.sender import send_error_alert
        send_error_alert(
            f"data.get_realtime_price 최종 실패 ({code6})",
            e,
            traceback.format_exc(),
        )
    except Exception:
        pass
    return {}
