# stock/indicators.py
# RSI, 이동평균, 거래량, 캔들 패턴 등 기술적 지표 계산
# 참고: TradingAgents Technical Analyst 에이전트 구조

import pandas as pd
import logging

logger = logging.getLogger("sori.stock.indicators")


def calc_rsi(df: pd.DataFrame, period: int = 14) -> float:
    """RSI 계산. 최근 값 반환."""
    if df.empty or len(df) < period + 1:
        return None
    delta = df["Close"].diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss
    rsi = 100 - (100 / (1 + rs))
    return round(float(rsi.iloc[-1]), 2)


def calc_ma(df: pd.DataFrame, windows: list[int] = [5, 20, 60]) -> dict:
    """이동평균선 계산. {5: 가격, 20: 가격, 60: 가격}"""
    if df.empty:
        return {}
    result = {}
    for w in windows:
        if len(df) >= w:
            result[w] = round(float(df["Close"].rolling(w).mean().iloc[-1]), 2)
    return result


def calc_volume_signal(df: pd.DataFrame) -> dict:
    """거래량 신호. 최근 5일 평균 대비 오늘 거래량 배율."""
    if df.empty or len(df) < 6:
        return {}
    recent_vol = df["Volume"].iloc[-1]
    avg_vol = df["Volume"].iloc[-6:-1].mean()
    ratio = round(recent_vol / avg_vol, 2) if avg_vol > 0 else 0
    return {
        "today": int(recent_vol),
        "avg5": int(avg_vol),
        "ratio": float(ratio),
        "signal": "급등" if ratio >= 2.0 else "증가" if ratio >= 1.3 else "보통",
    }


def calc_price_change(df: pd.DataFrame) -> dict:
    """전일 대비 등락률."""
    if df.empty or len(df) < 2:
        return {}
    prev = df["Close"].iloc[-2]
    curr = df["Close"].iloc[-1]
    change_pct = round((curr - prev) / prev * 100, 2)
    return {
        "current": int(round(float(curr), 0)),
        "prev": int(round(float(prev), 0)),
        "change_pct": float(change_pct),
        "signal": "상승" if change_pct > 0 else "하락" if change_pct < 0 else "보합",
    }


def get_all_indicators(df: pd.DataFrame) -> dict:
    """모든 지표 한번에 반환."""
    return {
        "rsi": calc_rsi(df),
        "ma": calc_ma(df),
        "volume": calc_volume_signal(df),
        "price": calc_price_change(df),
    }
