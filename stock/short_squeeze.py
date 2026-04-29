# stock/short_squeeze.py
# 공매도 + 대차거래 추이 분석 → 공포 지수 + 쇼트 스퀴즈 알림

import logging
from datetime import datetime, timedelta
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.short_squeeze")

# OHLCV + 실시간 가격 (조건 B/C용)
from stock.data import get_ohlcv, get_realtime_price

try:
    import pandas as pd
except ImportError:
    pd = None

_KIWOOM_SKIP_LOGGED: set[str] = set()


def _kiwoom_ready(feature: str) -> bool:
    if kw.is_configured():
        return True
    if feature not in _KIWOOM_SKIP_LOGGED:
        logger.info("키움 API 미설정 — %s 스킵", feature)
        _KIWOOM_SKIP_LOGGED.add(feature)
    return False


def get_short_selling_trend(code: str, days: int = 20) -> list[dict]:
    """
    ka10014 — 공매도추이요청.
    반환: [{date, close, change_pct, volume, shorts_qty, over_shorts_qty, trade_weight, shorts_amount, shorts_avg}, ...]
    """
    if not _kiwoom_ready("공매도 추이 조회"):
        return []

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
    if not _kiwoom_ready("대차거래 내역 조회"):
        return []

    if not dt:
        dt = datetime.today().strftime("%Y%m%d")

    def _fetch(d: str) -> list:
        return kw._call_all(
            "ka90012", "/api/dostk/slb",
            {"dt": d, "mrkt_tp": market},
            list_key="dbrt_trde_prps",
        )

    try:
        items = _fetch(dt)
        # 장중/당일 집계 지연으로 0건이 흔함 → 전일로 자동 fallback
        if not items:
            y = (datetime.strptime(dt, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
            items = _fetch(y)
            if items:
                logger.info("대차거래 내역 당일 0건 → 전일(%s) fallback 사용", y)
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
    공포 지수 = 변동성 Z-Score (20일 ATR 기반).
    당일 변동폭이 평소 대비 얼마나 극단적인지 통계적으로 측정.
    Z-Score >= 3.0 → 하루 1~2회 수준의 진짜 이벤트만 잡음.
    """
    if pd is None:
        return {"z_score": 0, "signal": "pandas 없음", "atr_20": 0, "today_tr": 0}

    df = get_ohlcv(code, days=25)
    if len(df) < 21:
        return {"z_score": 0, "signal": "데이터 부족", "atr_20": 0, "today_tr": 0}

    # True Range
    df["tr1"] = df["High"] - df["Low"]
    df["tr2"] = (df["High"] - df["Close"].shift(1)).abs()
    df["tr3"] = (df["Low"] - df["Close"].shift(1)).abs()
    df["tr"] = df[["tr1", "tr2", "tr3"]].max(axis=1)

    # 20일 ATR & std
    atr_20 = df["tr"].iloc[-21:-1].mean()
    std_20 = df["tr"].iloc[-21:-1].std()
    today_tr = df["tr"].iloc[-1]

    if std_20 == 0 or pd.isna(std_20):
        z_score = 0.0
    else:
        z_score = (today_tr - atr_20) / std_20

    signal = "중립"
    if z_score >= 3.0:
        signal = "🔴 공포지수 폭발 (Z-Score {:.1f})".format(z_score)
    elif z_score >= 2.0:
        signal = "🟡 변동성 확대 (Z-Score {:.1f})".format(z_score)

    return {
        "code": code,
        "z_score": round(z_score, 2),
        "atr_20": round(atr_20, 2),
        "today_tr": round(today_tr, 2),
        "signal": signal,
    }


# 스케줄러 실시간 알림: 하루 1~2회 목표로 기준 강화
_SHORT_SQ_MIN_RISE = 7.0
_SHORT_SQ_MIN_VOL_X = 3.5


def get_short_squeeze_candidates(
    market: str = "001",
    top_n: int = 10,
    loan_stocks: list[dict] | None = None,
    scan_limit: int = 50,
) -> list[dict]:
    """
    쇼트 스퀴즈 후보 — 3조건 교집합.
    A) 대차거래 상위 50개 (잠재력)
    B) 당일 주가 +4% 이상 (트리거, 모듈 상수로 조절)
    C) 당일 거래량 >= 5일 평균 * 220% (확인, 모듈 상수로 조절)
    """
    if loan_stocks is None:
        loan_stocks = get_securities_loan_by_stock(market=market)
    if not loan_stocks:
        return []

    # 조건 A 후보: 대차거래 상위 50개
    loan_stocks = [dict(s) for s in loan_stocks]
    loan_stocks.sort(key=lambda x: x["balance_qty"], reverse=True)
    top50 = loan_stocks[:max(1, scan_limit)]

    candidates = []
    for s in top50:
        code = s["code"]

        # 조건 B: 당일 등락률 (기본 +4%)
        try:
            price_info = get_realtime_price(code)
            change_pct = price_info.get("change_pct")
            if change_pct is None:
                df = get_ohlcv(code, days=2)
                if len(df) >= 2:
                    change_pct = (df.iloc[-1]["Close"] - df.iloc[-2]["Close"]) / df.iloc[-2]["Close"] * 100
                else:
                    continue
            if change_pct < _SHORT_SQ_MIN_RISE:
                continue
        except Exception:
            continue

        # 조건 C: 거래량 >= 5일 평균 * 배수 (기본 2.2배)
        try:
            df = get_ohlcv(code, days=7)
            if len(df) < 6:
                continue
            avg_vol = df.iloc[-6:-1]["Volume"].mean()
            today_vol = df.iloc[-1]["Volume"]
            if today_vol < avg_vol * _SHORT_SQ_MIN_VOL_X:
                continue
        except Exception:
            continue

        # 공매도 잔고 추가 (정보용)
        shorts = get_short_selling_trend(code, days=5)
        s["shorts_qty"] = shorts[-1]["shorts_qty"] if shorts else 0
        s["change_pct"] = round(change_pct, 1)
        s["volume_ratio"] = round(today_vol / avg_vol, 1) if avg_vol > 0 else 0
        candidates.append(s)

    candidates.sort(key=lambda x: x["balance_qty"], reverse=True)
    return candidates[:top_n]
