# stock/indicators.py
# Phase 1+2 기술적 지표 엔진
#
# Phase 1: MA 배열도, 골든/데드크로스, RSI, 볼린저밴드, ATR, Volume Ratio, 켈리, 복합 스코어
# Phase 2: MACD, 투자자 수급 신호, 팩터 스코어링 (모멘텀/퀄리티/밸류/저변동성)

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
    if loss.iloc[-1] == 0:
        return 100.0 if gain.iloc[-1] > 0 else 50.0
    rs = gain / loss
    return round(float((100 - 100 / (1 + rs)).iloc[-1]), 2)


def calc_ma(df: pd.DataFrame, windows: list[int] = [5, 20, 50, 120]) -> dict:
    """이동평균. {5: 가격, 20: 가격, 50: 가격, 120: 가격}"""
    result = {}
    for w in windows:
        if len(df) >= w:
            result[w] = round(float(df["Close"].rolling(w).mean().iloc[-1]), 0)
    return result


def calc_ma_alignment(ma: dict) -> dict:
    """
    MA 배열도 스코어 (0~4).
    4: 완전 정배열 MA5>MA20>MA50>MA120
    3: MA5>MA20>MA50
    2: MA5>MA20
    0~1: 역배열 또는 혼조
    """
    score = 0
    pairs = [(5,20), (20,50), (50,120)]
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
# Phase 2 — MACD
# ─────────────────────────────────────────

def calc_macd(df: pd.DataFrame, fast: int = 12, slow: int = 26, signal: int = 9) -> dict:
    """
    MACD = EMA12 - EMA26
    시그널선 = MACD의 EMA9
    히스토그램 = MACD - 시그널선

    매수: 히스토그램 양전환 (음→양)
    매도: 히스토그램 음전환 (양→음)
    """
    if len(df) < slow + signal:
        return {}
    close   = df["Close"]
    ema_f   = close.ewm(span=fast,   adjust=False).mean()
    ema_s   = close.ewm(span=slow,   adjust=False).mean()
    macd    = ema_f - ema_s
    sig     = macd.ewm(span=signal,  adjust=False).mean()
    hist    = macd - sig

    curr_hist = float(hist.iloc[-1])
    prev_hist = float(hist.iloc[-2])
    curr_macd = float(macd.iloc[-1])
    curr_sig  = float(sig.iloc[-1])

    # 히스토그램 전환 감지
    if prev_hist < 0 <= curr_hist:
        cross_type, cross_signal = "골든크로스 (히스토그램 양전환)", 1
    elif prev_hist > 0 >= curr_hist:
        cross_type, cross_signal = "데드크로스 (히스토그램 음전환)", -1
    else:
        cross_type, cross_signal = None, 0

    # 추세 방향
    if curr_macd > curr_sig and curr_hist > 0:
        trend, trend_signal = "상승 추세", 1
    elif curr_macd < curr_sig and curr_hist < 0:
        trend, trend_signal = "하락 추세", -1
    else:
        trend, trend_signal = "전환 중", 0

    return {
        "macd":       round(curr_macd, 2),
        "signal":     round(curr_sig, 2),
        "histogram":  round(curr_hist, 2),
        "cross":      cross_type,
        "cross_signal": cross_signal,
        "trend":      trend,
        "trend_signal": trend_signal,
        "signal_val": max(cross_signal, trend_signal) if cross_signal != 0 else trend_signal,
    }


# ─────────────────────────────────────────
# Phase 2 — 투자자 수급 신호 수치화
# ─────────────────────────────────────────

def calc_investor_signal(investor: dict) -> dict:
    """
    외국인/기관/개인 순매수 → 수급 신호 스코어.
    investor: get_investor_trading() 반환값
    """
    if not investor:
        return {"score": 0, "label": "수급 데이터 없음", "signal": 0}

    score = 0
    details = []
    unit = str(investor.get("_unit") or "주")

    def parse_amount(val_str) -> int | None:
        """'+1,234,567' → 1234567"""
        try:
            return int(str(val_str).replace(",", "").replace("+", ""))
        except Exception:
            return None

    foreign = parse_amount(investor.get("외국인"))
    inst    = parse_amount(investor.get("기관"))
    indiv   = parse_amount(investor.get("개인"))

    for name, value in (("외국인", foreign), ("기관", inst), ("개인", indiv)):
        if value is None:
            details.append(f"{name} 미확인")
    if foreign is None and inst is None:
        return {"score": 0, "label": "수급 미확인", "details": " | ".join(details), "signal": 0}

    is_amount = unit == "원"
    foreign_strong = 5_000_000_000 if is_amount else 50_000
    inst_strong = 3_000_000_000 if is_amount else 30_000
    display_divisor = 100_000_000 if is_amount else 1
    display_unit = "억 원" if is_amount else "주"

    def fmt_flow(v: int) -> str:
        if is_amount:
            return f"{v // display_divisor:+,}{display_unit}"
        return f"{v:+,}{display_unit}"

    # 외국인 순매수
    if foreign is not None and foreign > 0:
        score += 2 if foreign >= foreign_strong else 1
        details.append(f"외국인 순매수 {fmt_flow(foreign)}")
    elif foreign is not None and foreign < 0:
        score -= 1
        details.append(f"외국인 순매도 {fmt_flow(foreign)}")

    # 기관 순매수
    if inst is not None and inst > 0:
        score += 2 if inst >= inst_strong else 1
        details.append(f"기관 순매수 {fmt_flow(inst)}")
    elif inst is not None and inst < 0:
        score -= 1
        details.append(f"기관 순매도 {fmt_flow(inst)}")

    # 외국인+기관 동반 매수 보너스
    if foreign is not None and foreign > 0 and inst is not None and inst > 0:
        score += 1
        details.append("외국인+기관 동반 매수 ★")

    # 개인 과매수 경고 (개인만 사고 기관/외국인 매도)
    if indiv is not None and indiv > 0 and foreign is not None and foreign < 0 and inst is not None and inst < 0:
        score -= 1
        details.append("⚠️ 개인만 매수 (세력 이탈 가능성)")

    label_map = {
        (4, 99):  "수급 최강 ★★★",
        (2, 3):   "수급 양호 ★★",
        (1, 1):   "수급 보통 ★",
        (-99, 0): "수급 약세",
    }
    label = "수급 보통"
    for (lo, hi), lbl in label_map.items():
        if lo <= score <= hi:
            label = lbl
            break

    signal = 1 if score >= 2 else (-1 if score <= -1 else 0)
    return {
        "score":   score,
        "label":   label,
        "details": " | ".join(details) if details else "중립",
        "signal":  signal,
    }


# ─────────────────────────────────────────
# Phase 2 — 팩터 스코어링
# ─────────────────────────────────────────

def calc_factor_score(df: pd.DataFrame, fund: dict) -> dict:
    """
    팩터 스코어 (0~100점).
    모멘텀 35% + 퀄리티 30% + 밸류 20% + 저변동성 15%

    단일 종목 절대 스코어로 사용 (상대 랭킹 없이도 의미 있도록 설계)
    """
    scores = {}

    # ── 모멘텀 (35%) ────────────────────────
    # 3개월 수익률 기반
    if len(df) >= 60:
        ret_3m = (float(df["Close"].iloc[-1]) / float(df["Close"].iloc[-60]) - 1) * 100
        # +15% 이상 → 100점, 0% → 50점, -15% 이하 → 0점
        momentum_score = max(0, min(100, 50 + ret_3m * (50/15)))
    else:
        momentum_score = 50  # 데이터 부족 시 중립
    scores["momentum"] = round(momentum_score, 1)

    # ── 퀄리티 (30%) ────────────────────────
    # ROE 대신 PER 역수(수익성) + PBR로 추정
    per  = fund.get("per", 0) or 0
    pbr  = fund.get("pbr", 0) or 0
    div  = fund.get("div", 0) or 0
    if per > 0:
        # PER 10 이하 → 고득점, 30 이상 → 저득점
        quality_score = max(0, min(100, 100 - (per - 10) * 3))
        quality_score += min(20, div * 4)   # 배당률 보너스
    else:
        quality_score = 40
    scores["quality"] = round(min(100, quality_score), 1)

    # ── 밸류 (20%) ───────────────────────────
    # PBR 낮을수록 저평가
    if pbr > 0:
        # PBR 0.5 이하 → 100점, 1.0 → 70점, 3.0 이상 → 0점
        value_score = max(0, min(100, 100 - (pbr - 0.5) * 40))
    else:
        value_score = 40
    scores["value"] = round(value_score, 1)

    # ── 저변동성 (15%) ───────────────────────
    if len(df) >= 60:
        vol_60 = float(df["Close"].pct_change().rolling(60).std().iloc[-1]) * 100
        # 변동성 1% 이하 → 100점, 3% 이상 → 0점
        lowvol_score = max(0, min(100, 100 - (vol_60 - 1) * 50))
    else:
        lowvol_score = 50
    scores["low_vol"] = round(lowvol_score, 1)

    # ── 종합 팩터 스코어 ─────────────────────
    weights = {"momentum": 0.35, "quality": 0.30, "value": 0.20, "low_vol": 0.15}
    composite = sum(scores[k] * weights[k] for k in scores)

    if composite >= 70:
        label, signal = "우량 종목 ★★★", 1
    elif composite >= 55:
        label, signal = "양호 ★★", 1
    elif composite >= 40:
        label, signal = "보통 ★", 0
    else:
        label, signal = "주의 필요", -1

    return {
        "composite":  round(composite, 1),
        "momentum":   scores["momentum"],
        "quality":    scores["quality"],
        "value":      scores["value"],
        "low_vol":    scores["low_vol"],
        "label":      label,
        "signal":     signal,
    }


# ─────────────────────────────────────────
# 복합 신호 스코어 — Phase 1+2
# ─────────────────────────────────────────

def calc_composite_signal(rsi, ma_align, cross, bb, volume,
                           macd=None, investor_signal=None, factor=None) -> dict:
    """
    Phase 1+2 복합 신호 스코어.

    Phase 1: 추세(MA배열도) + 모멘텀(RSI) + 볼린저 + 거래량 + 크로스
    Phase 2: MACD + 투자자수급 + 팩터스코어

    스코어:
      MA 배열도:      -2 ~ +2
      RSI:           -1 ~ +1
      볼린저밴드:     -1 ~ +1
      거래량:        -1 ~ +1
      MA 크로스:     -1 ~ +1
      MACD:          -2 ~ +2
      투자자 수급:   -1 ~ +2
      팩터 스코어:   -1 ~ +1
    """
    score = 0
    breakdown = []

    # ── Phase 1 ──────────────────────────
    align_score = ma_align.get("score", 0) or 0
    align_max   = ma_align.get("max", 3) or 3
    if align_score == align_max:
        score += 2; breakdown.append("MA 완전정배열 +2")
    elif align_score >= align_max - 1:
        score += 1; breakdown.append("MA 정배열 +1")
    elif align_score <= 1:
        score -= 2; breakdown.append("MA 역배열 -2")

    if rsi is not None:
        if rsi < 30:
            score += 1; breakdown.append(f"RSI 과매도({rsi}) +1")
        elif rsi > 70:
            score -= 1; breakdown.append(f"RSI 과매수({rsi}) -1")

    bb_sig = bb.get("signal", 0)
    score += bb_sig
    if bb_sig: breakdown.append(f"볼린저 {bb.get('label','')} {'+' if bb_sig>0 else ''}{bb_sig}")

    vol_sig = volume.get("signal", 0)
    score += vol_sig
    if vol_sig: breakdown.append(f"거래량 {volume.get('label','')} {'+' if vol_sig>0 else ''}{vol_sig}")

    cross_sig = cross.get("signal", 0)
    score += cross_sig
    if cross_sig: breakdown.append(f"크로스 {cross.get('type','')} {'+' if cross_sig>0 else ''}{cross_sig}")

    # ── Phase 2 ──────────────────────────
    if macd:
        # MACD 크로스 강한 신호
        mc_sig = macd.get("cross_signal", 0)
        mt_sig = macd.get("trend_signal", 0)
        macd_total = mc_sig * 2 + mt_sig  # 크로스 가중치 2배
        macd_total = max(-2, min(2, macd_total))
        score += macd_total
        if macd_total: breakdown.append(f"MACD {macd.get('trend','')} {'+' if macd_total>0 else ''}{macd_total}")

    if investor_signal:
        inv_sig = investor_signal.get("signal", 0)
        inv_score = investor_signal.get("score", 0)
        bonus = min(2, max(-1, inv_score // 2))  # 최대 +2
        score += bonus
        if bonus: breakdown.append(f"수급 {investor_signal.get('label','')} {'+' if bonus>0 else ''}{bonus}")

    if factor:
        f_sig = factor.get("signal", 0)
        score += f_sig
        if f_sig: breakdown.append(f"팩터 {factor.get('label','')} {'+' if f_sig>0 else ''}{f_sig}")

    # 판정
    if score >= 5:
        action, confidence = "강한 매수", "높음"
    elif score >= 3:
        action, confidence = "매수", "높음"
    elif score >= 1:
        action, confidence = "매수 검토", "중간"
    elif score <= -4:
        action, confidence = "강한 매도", "높음"
    elif score <= -2:
        action, confidence = "매도", "높음"
    elif score <= -1:
        action, confidence = "관망", "낮음"
    else:
        action, confidence = "관망", "중간"

    return {
        "score":      score,
        "action":     action,
        "confidence": confidence,
        "breakdown":  " / ".join(breakdown) if breakdown else "신호 없음",
    }


# ─────────────────────────────────────────
# 통합 호출
# ─────────────────────────────────────────

def get_all_indicators(df: pd.DataFrame, fund: dict = None, investor: dict = None) -> dict:
    """Phase 1+2 지표를 한 번에 계산해서 반환."""
    fund     = fund or {}
    investor = investor or {}

    ma         = calc_ma(df)
    rsi        = calc_rsi(df)
    ma_align   = calc_ma_alignment(ma)
    cross      = calc_cross(df)
    bb         = calc_bollinger(df)
    atr        = calc_atr(df)
    volume     = calc_volume(df)
    price      = calc_price_change(df)
    macd       = calc_macd(df)
    inv_signal = calc_investor_signal(investor)
    factor     = calc_factor_score(df, fund)
    composite  = calc_composite_signal(rsi, ma_align, cross, bb, volume,
                                        macd, inv_signal, factor)

    return {
        "price":          price,
        "ma":             ma,
        "ma_align":       ma_align,
        "cross":          cross,
        "rsi":            rsi,
        "bollinger":      bb,
        "macd":           macd,
        "atr":            atr,
        "volume":         volume,
        "investor_signal": inv_signal,
        "factor":         factor,
        "composite":      composite,
    }
