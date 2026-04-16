# stock/indicators.py
# Phase 1 기술적 지표 엔진
#
# 포함 지표:
#   - MA 배열도 (MA5/20/60/120 정배열 스코어 0~4)
#   - 골든크로스 / 데드크로스 감지
#   - RSI(14) — 과매도/과매수
#   - 볼린저밴드 — %B, 밴드폭(스퀴즈 감지)
#   - ATR(14) — 손절폭 계산
#   - Volume Ratio — 수급 확인
#   - 켈리 공식 — 포지션 사이징
#   - 복합 신호 스코어 — 매수/매도/관망 종합 판단

import pandas as pd
import numpy as np
import logging

logger = logging.getLogger("sori.stock.indicators")


# ─────────────────────────────────────────
# 개별 지표
# ─────────────────────────────────────────

def calc_rsi(df: pd.DataFrame, period: int = 14) -> float | None:
    if df.empty or len(df) < period + 1:
        return None
    delta = df["Close"].diff()
    gain  = delta.clip(lower=0).rolling(period).mean()
    loss  = (-delta.clip(upper=0)).rolling(period).mean()
    rs    = gain / loss
    return round(float((100 - 100 / (1 + rs)).iloc[-1]), 2)


def calc_ma(df: pd.DataFrame, windows: list[int] = [5, 20, 60, 120]) -> dict:
    """이동평균. {5: 가격, 20: 가격, 60: 가격, 120: 가격}"""
    result = {}
    for w in windows:
        if len(df) >= w:
            result[w] = round(float(df["Close"].rolling(w).mean().iloc[-1]), 0)
    return result


def calc_ma_alignment(ma: dict) -> dict:
    """
    MA 배열도 스코어 (0~4).
    4: 완전 정배열 MA5>MA20>MA60>MA120
    3: MA5>MA20>MA60
    2: MA5>MA20
    0~1: 역배열 또는 혼조
    """
    score = 0
    pairs = [(5,20), (20,60), (60,120)]
    available = []
    for a, b in pairs:
        if a in ma and b in ma:
            available.append((a, b))
            if ma[a] > ma[b]:
                score += 1

    if not available:
        return {"score": None, "label": "데이터 부족", "signal": 0}

    max_score = len(available)
    label_map = {
        max_score:     "완전 정배열 ▲▲",
        max_score - 1: "정배열 ▲",
        1:             "혼조 →",
        0:             "역배열 ▼▼",
    }
    label = label_map.get(score, "혼조 →")
    signal = 1 if score >= max_score - 1 else (-1 if score <= 1 else 0)
    return {"score": score, "max": max_score, "label": label, "signal": signal}


def calc_cross(df: pd.DataFrame) -> dict:
    """
    골든크로스 / 데드크로스 감지.
    최근 3일 내 MA5-MA20 교차 여부 확인.
    """
    if len(df) < 22:
        return {"type": None, "signal": 0}
    ma5  = df["Close"].rolling(5).mean()
    ma20 = df["Close"].rolling(20).mean()
    diff      = ma5 - ma20
    prev_diff = diff.shift(1)

    # 최근 3봉 내 교차
    for i in range(-1, -4, -1):
        if prev_diff.iloc[i] <= 0 < diff.iloc[i]:
            return {"type": "골든크로스", "signal": 1, "days_ago": abs(i)}
        if prev_diff.iloc[i] >= 0 > diff.iloc[i]:
            return {"type": "데드크로스", "signal": -1, "days_ago": abs(i)}
    return {"type": None, "signal": 0}


def calc_bollinger(df: pd.DataFrame, period: int = 20, std_mult: float = 2.0) -> dict:
    """
    볼린저밴드.
    %B: 0 이하=하단 이탈(과매도), 1 이상=상단 이탈(과매수)
    Squeeze: 밴드폭이 최근 20일 최소값 근처 → 변동성 폭발 직전
    """
    if len(df) < period:
        return {}
    close  = df["Close"]
    ma     = close.rolling(period).mean()
    std    = close.rolling(period).std()
    upper  = ma + std_mult * std
    lower  = ma - std_mult * std

    curr_close = float(close.iloc[-1])
    curr_upper = float(upper.iloc[-1])
    curr_lower = float(lower.iloc[-1])
    curr_ma    = float(ma.iloc[-1])

    band_width = (curr_upper - curr_lower) / curr_ma if curr_ma else 0
    pct_b = (curr_close - curr_lower) / (curr_upper - curr_lower) if (curr_upper - curr_lower) > 0 else 0.5

    # 스퀴즈: 현재 밴드폭이 20일 최소값의 1.1배 이하
    bw_series = (upper - lower) / ma
    squeeze = bool(band_width <= float(bw_series.rolling(20).min().iloc[-1]) * 1.1) if len(df) >= 40 else False

    if pct_b < 0:
        bb_signal, bb_label = 1, "하단 이탈 (과매도)"
    elif pct_b > 1:
        bb_signal, bb_label = -1, "상단 이탈 (과매수)"
    elif pct_b < 0.2:
        bb_signal, bb_label = 1, "하단 근접"
    elif pct_b > 0.8:
        bb_signal, bb_label = -1, "상단 근접"
    else:
        bb_signal, bb_label = 0, "중립"

    return {
        "upper":      round(curr_upper, 0),
        "middle":     round(curr_ma, 0),
        "lower":      round(curr_lower, 0),
        "pct_b":      round(pct_b, 3),
        "band_width": round(band_width * 100, 2),  # %
        "squeeze":    squeeze,
        "label":      bb_label,
        "signal":     bb_signal,
    }


def calc_atr(df: pd.DataFrame, period: int = 14) -> dict:
    """
    ATR(14) — 평균 실제 변동폭.
    손절가 = 현재가 - ATR × 1.5 (기본값)
    """
    if len(df) < period + 1:
        return {}
    high  = df["High"] if "High" in df.columns else df["Close"]
    low   = df["Low"]  if "Low"  in df.columns else df["Close"]
    close = df["Close"]

    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs(),
    ], axis=1).max(axis=1)

    atr   = float(tr.rolling(period).mean().iloc[-1])
    curr  = float(close.iloc[-1])
    stop1 = round(curr - atr * 1.0, 0)   # 보수적 손절 (ATR×1)
    stop2 = round(curr - atr * 1.5, 0)   # 표준 손절 (ATR×1.5)
    stop3 = round(curr - atr * 2.0, 0)   # 여유 손절 (ATR×2)

    return {
        "atr":    round(atr, 0),
        "atr_pct": round(atr / curr * 100, 2),
        "stop_tight":  int(stop1),
        "stop_normal": int(stop2),
        "stop_wide":   int(stop3),
    }


def calc_volume(df: pd.DataFrame) -> dict:
    """거래량 신호. 5일/20일 평균 대비 배율."""
    if len(df) < 6:
        return {}
    vol     = df["Volume"]
    today   = int(vol.iloc[-1])
    avg5    = float(vol.iloc[-6:-1].mean())
    avg20   = float(vol.iloc[-21:-1].mean()) if len(df) >= 21 else avg5
    ratio5  = round(today / avg5,  2) if avg5  > 0 else 0
    ratio20 = round(today / avg20, 2) if avg20 > 0 else 0

    if ratio5 >= 3.0:
        label, signal = "폭발 (세력/이슈)", 1
    elif ratio5 >= 2.0:
        label, signal = "급증", 1
    elif ratio5 >= 1.3:
        label, signal = "증가", 0
    elif ratio5 < 0.5:
        label, signal = "급감 (수급 소멸)", -1
    else:
        label, signal = "보통", 0

    return {
        "today":    today,
        "avg5":     int(avg5),
        "avg20":    int(avg20),
        "ratio5":   ratio5,
        "ratio20":  ratio20,
        "label":    label,
        "signal":   signal,
    }


def calc_price_change(df: pd.DataFrame) -> dict:
    if len(df) < 2:
        return {}
    curr = float(df["Close"].iloc[-1])
    prev = float(df["Close"].iloc[-2])
    pct  = round((curr - prev) / prev * 100, 2)
    return {
        "current":    int(curr),
        "prev":       int(prev),
        "change_pct": pct,
        "signal":     "상승" if pct > 0 else "하락" if pct < 0 else "보합",
    }


# ─────────────────────────────────────────
# 켈리 공식 — 포지션 사이징
# ─────────────────────────────────────────

def calc_kelly(win_rate: float, avg_profit_pct: float, avg_loss_pct: float) -> dict:
    """
    Half Kelly 포지션 비율 계산.
    win_rate: 0.0~1.0
    avg_profit_pct: 평균 수익률 (예: 0.05 = 5%)
    avg_loss_pct:   평균 손실률 (예: 0.03 = 3%, 양수로 입력)
    """
    if avg_loss_pct <= 0:
        return {"full_kelly": 0, "half_kelly": 0, "label": "계산 불가"}
    b = avg_profit_pct / avg_loss_pct
    p = win_rate
    q = 1 - p
    full_kelly = (b * p - q) / b
    half_kelly = max(0.0, min(full_kelly * 0.5, 0.25))  # 최대 25% 캡
    return {
        "full_kelly": round(full_kelly * 100, 1),
        "half_kelly": round(half_kelly * 100, 1),
        "label": f"총자산의 {round(half_kelly * 100, 1)}% 진입 권장",
    }


# ─────────────────────────────────────────
# 복합 신호 스코어 — Phase 1 핵심
# ─────────────────────────────────────────

def calc_composite_signal(rsi, ma_align, cross, bb, volume) -> dict:
    """
    추세 + 모멘텀 + 수급 3요소가 동시 일치할 때만 강한 신호.

    스코어링:
      추세  (MA 배열도):   -2 ~ +2
      모멘텀(RSI):        -1 ~ +1
      볼린저밴드:         -1 ~ +1
      거래량(수급):       -1 ~ +1
      골든/데드크로스:    -1 ~ +1 (보너스)
    """
    score = 0

    # 1. 추세 (MA 배열도) — 가중치 높음
    align_score = ma_align.get("score", 0) or 0
    align_max   = ma_align.get("max", 3) or 3
    if align_score == align_max:
        score += 2
    elif align_score >= align_max - 1:
        score += 1
    elif align_score <= 1:
        score -= 2

    # 2. 모멘텀 (RSI)
    if rsi is not None:
        if rsi < 30:
            score += 1    # 과매도 → 매수 기회
        elif rsi > 70:
            score -= 1    # 과매수 → 주의
        elif 40 <= rsi <= 60:
            score += 0    # 중립

    # 3. 볼린저밴드
    score += bb.get("signal", 0)

    # 4. 거래량 수급
    score += volume.get("signal", 0)

    # 5. 크로스 (보너스/패널티)
    score += cross.get("signal", 0)

    # 판정
    if score >= 3:
        action, confidence = "매수", "높음"
    elif score >= 1:
        action, confidence = "매수 검토", "중간"
    elif score <= -3:
        action, confidence = "매도", "높음"
    elif score <= -1:
        action, confidence = "관망", "낮음"
    else:
        action, confidence = "관망", "중간"

    return {
        "score":      score,
        "action":     action,
        "confidence": confidence,
    }


# ─────────────────────────────────────────
# 통합 호출
# ─────────────────────────────────────────

def get_all_indicators(df: pd.DataFrame) -> dict:
    """모든 Phase 1 지표를 한 번에 계산해서 반환."""
    ma       = calc_ma(df)
    rsi      = calc_rsi(df)
    ma_align = calc_ma_alignment(ma)
    cross    = calc_cross(df)
    bb       = calc_bollinger(df)
    atr      = calc_atr(df)
    volume   = calc_volume(df)
    price    = calc_price_change(df)
    composite = calc_composite_signal(rsi, ma_align, cross, bb, volume)

    return {
        "price":     price,
        "ma":        ma,
        "ma_align":  ma_align,
        "cross":     cross,
        "rsi":       rsi,
        "bollinger": bb,
        "atr":       atr,
        "volume":    volume,
        "composite": composite,
    }
