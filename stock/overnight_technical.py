from __future__ import annotations

import math
from typing import Any

import pandas as pd


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        v = float(value)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _last(series: pd.Series, default: float = 0.0) -> float:
    if series is None or series.empty:
        return default
    return _num(series.iloc[-1], default)


def _pct(a: float, b: float) -> float:
    return (a - b) / b * 100 if b else 0.0


def _star_text(score: float) -> str:
    n = int(round(_clamp(score, 0, 100) / 20))
    return "★" * n + "☆" * (5 - n)


def _rsi(close: pd.Series, period: int = 14) -> float | None:
    if len(close) < period + 1:
        return None
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss
    return round(_last(100 - 100 / (1 + rs), 50.0), 2)


def _macd(close: pd.Series) -> dict:
    if len(close) < 35:
        return {}
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - signal
    return {
        "macd": round(_last(macd), 2),
        "signal": round(_last(signal), 2),
        "histogram": round(_last(hist), 2),
        "histogram_prev": round(_num(hist.iloc[-2]) if len(hist) >= 2 else 0.0, 2),
        "histogram_slope": round(_last(hist) - (_num(hist.iloc[-2]) if len(hist) >= 2 else 0.0), 2),
    }


def _bollinger(close: pd.Series, period: int = 20) -> dict:
    if len(close) < period:
        return {}
    ma = close.rolling(period).mean()
    std = close.rolling(period).std()
    upper = ma + std * 2
    lower = ma - std * 2
    width = upper - lower
    curr = _last(close)
    mid = _last(ma)
    up = _last(upper)
    low = _last(lower)
    pct_b = (curr - low) / (up - low) if up > low else 0.5
    bw_pct = (up - low) / mid * 100 if mid else 0.0
    bw_series = width / ma * 100
    squeeze = False
    if len(close) >= 40:
        recent_min = _last(bw_series.rolling(20).min())
        squeeze = bw_pct <= recent_min * 1.15 if recent_min else False
    return {
        "upper": round(up, 0),
        "middle": round(mid, 0),
        "lower": round(low, 0),
        "pct_b": round(pct_b, 3),
        "band_width_pct": round(bw_pct, 2),
        "squeeze": bool(squeeze),
    }


def _atr(df: pd.DataFrame, period: int = 14) -> dict:
    if len(df) < period + 1:
        return {}
    high = df["High"]
    low = df["Low"]
    close = df["Close"]
    tr = pd.concat(
        [
            high - low,
            (high - close.shift(1)).abs(),
            (low - close.shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = _last(tr.rolling(period).mean())
    curr = _last(close)
    return {
        "atr": round(atr, 0),
        "atr_pct": round(atr / curr * 100, 2) if curr else 0.0,
    }


def _obv(close: pd.Series, volume: pd.Series) -> dict:
    if len(close) < 8 or len(volume) < 8:
        return {}
    direction = close.diff().fillna(0).apply(lambda x: 1 if x > 0 else -1 if x < 0 else 0)
    obv = (direction * volume).cumsum()
    recent = _last(obv)
    prev = _num(obv.iloc[-6]) if len(obv) >= 6 else recent
    avg_vol = _num(volume.iloc[-20:].mean(), 1.0)
    slope_units = (recent - prev) / avg_vol if avg_vol else 0.0
    return {
        "value": round(recent, 0),
        "slope_units": round(slope_units, 2),
        "rising": slope_units > 0.4,
    }


def analyze_overnight_setup(
    df: pd.DataFrame,
    *,
    current_price: float | int | None = None,
) -> dict:
    """
    종가 매수 → 다음날 개장 초반 매도 전략 전용 4축 기술분석.
    일반 장기투자 신호가 아니라, 오늘 종가 진입의 확률/위험을 평가한다.
    """
    if df is None or df.empty or "Close" not in df.columns:
        return {
            "strategy": "close_to_next_morning",
            "score": 0.0,
            "stars": "☆☆☆☆☆",
            "verdict": "데이터 부족",
            "current_phase": "판단 불가",
            "risk_flags": ["가격 데이터 부족"],
            "positive_flags": [],
            "axes": {},
            "levels": {},
        }

    data = df.copy()
    for col in ("Open", "High", "Low", "Close", "Volume"):
        if col not in data.columns:
            data[col] = data["Close"] if col != "Volume" else 0
        data[col] = pd.to_numeric(data[col], errors="coerce").ffill().fillna(0)

    close = data["Close"]
    volume = data["Volume"]
    price = _num(current_price, _last(close))
    if price <= 0:
        price = _last(close)

    ema20 = _last(close.ewm(span=20, adjust=False).mean())
    ema50 = _last(close.ewm(span=50, adjust=False).mean()) if len(close) >= 50 else 0.0
    ema200 = _last(close.ewm(span=200, adjust=False).mean()) if len(close) >= 200 else 0.0
    ema20_prev5 = _num(close.ewm(span=20, adjust=False).mean().iloc[-6]) if len(close) >= 26 else ema20
    ema20_slope_pct = _pct(ema20, ema20_prev5)
    dist_ema20_pct = _pct(price, ema20)

    rsi = _rsi(close)
    macd = _macd(close)
    bb = _bollinger(close)
    atr = _atr(data)
    obv = _obv(close, volume)

    avg5 = _num(volume.iloc[-6:-1].mean()) if len(volume) >= 6 else _num(volume.mean())
    avg20 = _num(volume.iloc[-21:-1].mean()) if len(volume) >= 21 else avg5
    today_vol = _num(volume.iloc[-1])
    vol_ratio5 = today_vol / avg5 if avg5 else 0.0
    vol_ratio20 = today_vol / avg20 if avg20 else 0.0
    prev_close = _num(close.iloc[-2]) if len(close) >= 2 else price
    day_change_pct = _pct(price, prev_close)

    typical = (data["High"] + data["Low"] + data["Close"]) / 3
    vwap20 = _num((typical.iloc[-20:] * volume.iloc[-20:]).sum() / volume.iloc[-20:].sum()) if _num(volume.iloc[-20:].sum()) else 0.0

    trend_score = 0.0
    trend_notes = []
    if ema20 and price > ema20:
        trend_score += 8
        trend_notes.append("현재가가 EMA20 위")
    if ema20 and ema50 and ema20 > ema50:
        trend_score += 8
        trend_notes.append("EMA20 > EMA50")
    if ema50 and ema200 and ema50 > ema200:
        trend_score += 5
        trend_notes.append("EMA50 > EMA200")
    elif len(close) < 200 and ema50:
        trend_score += 3
    if ema20_slope_pct > 0:
        trend_score += 5
        trend_notes.append("EMA20 기울기 상승")
    if 0 <= dist_ema20_pct <= 8:
        trend_score += 4
        trend_notes.append("EMA20 대비 과열 아님")
    elif dist_ema20_pct > 14:
        trend_notes.append("EMA20 대비 과도한 이격")
    trend_score = _clamp(trend_score, 0, 30)

    momentum_score = 0.0
    momentum_notes = []
    if rsi is None:
        momentum_score += 8
        momentum_notes.append("RSI 데이터 부족")
    elif 55 <= rsi <= 68:
        momentum_score += 10
        momentum_notes.append("RSI 상승 최적 구간")
    elif 68 < rsi <= 75:
        momentum_score += 8
        momentum_notes.append("RSI 강하지만 과열 주의")
    elif 45 <= rsi < 55:
        momentum_score += 6
        momentum_notes.append("RSI 중립")
    elif 75 < rsi <= 82:
        momentum_score += 4
        momentum_notes.append("RSI 과열")
    else:
        momentum_score += 2
    hist = _num(macd.get("histogram"))
    hist_slope = _num(macd.get("histogram_slope"))
    if hist > 0:
        momentum_score += 6
        momentum_notes.append("MACD 히스토그램 양수")
    if hist_slope > 0:
        momentum_score += 5
        momentum_notes.append("MACD 가속")
    if _num(macd.get("macd")) > _num(macd.get("signal")):
        momentum_score += 4
        momentum_notes.append("MACD선 우위")
    momentum_score = _clamp(momentum_score, 0, 25)

    volatility_score = 0.0
    volatility_notes = []
    pct_b = _num(bb.get("pct_b"), 0.5)
    if 0.55 <= pct_b <= 0.95:
        volatility_score += 8
        volatility_notes.append("볼린저 상단 전 과열 아닌 상승 위치")
    elif 0.95 < pct_b <= 1.10:
        volatility_score += 5
        volatility_notes.append("상단 근접, 추격 주의")
    elif 0.35 <= pct_b < 0.55:
        volatility_score += 4
        volatility_notes.append("중심선 부근")
    elif pct_b > 1.10:
        volatility_score += 1
        volatility_notes.append("밴드 상단 과확장")
    atr_pct = _num(atr.get("atr_pct"))
    if 0 < atr_pct <= 4:
        volatility_score += 6
        volatility_notes.append("ATR 안정")
    elif atr_pct <= 7:
        volatility_score += 4
        volatility_notes.append("ATR 보통")
    elif atr_pct <= 10:
        volatility_score += 2
        volatility_notes.append("ATR 높음")
    if 0 <= dist_ema20_pct <= 10:
        volatility_score += 4
    if bb.get("squeeze") and price >= _num(bb.get("middle")):
        volatility_score += 2
        volatility_notes.append("스퀴즈 이후 방향성 대기")
    volatility_score = _clamp(volatility_score, 0, 20)

    flow_score = 0.0
    flow_notes = []
    if vol_ratio20 >= 2.0:
        flow_score += 8
        flow_notes.append("20일 평균 대비 거래량 강함")
    elif vol_ratio20 >= 1.3:
        flow_score += 6
        flow_notes.append("거래량 증가")
    elif vol_ratio20 >= 0.8:
        flow_score += 3
    if vol_ratio5 >= 1.5:
        flow_score += 5
        flow_notes.append("5일 평균 대비 거래량 증가")
    elif vol_ratio5 >= 1.0:
        flow_score += 3
    if obv.get("rising"):
        flow_score += 5
        flow_notes.append("OBV 우상향")
    if vwap20 and price > vwap20:
        flow_score += 4
        flow_notes.append("20일 VWAP 위")
    if 0 < day_change_pct <= 12:
        flow_score += 3
        flow_notes.append("당일 상승 모멘텀 유지")
    elif day_change_pct > 18:
        flow_notes.append("당일 급등 과열")
    flow_score = _clamp(flow_score, 0, 25)

    risk_flags = []
    positive_flags = []
    if price < ema20:
        risk_flags.append("종가가 EMA20 아래")
    if rsi is not None and rsi >= 82:
        risk_flags.append(f"RSI {rsi:.1f} 과열")
    if dist_ema20_pct >= 14:
        risk_flags.append(f"EMA20 이격 {dist_ema20_pct:.1f}%")
    if atr_pct >= 10:
        risk_flags.append(f"ATR {atr_pct:.1f}% 고변동")
    if vol_ratio20 < 0.7:
        risk_flags.append(f"거래량 20일 평균 {vol_ratio20:.2f}배")
    if hist < 0 and hist_slope < 0:
        risk_flags.append("MACD 하락 가속")

    if price > ema20 and ema20_slope_pct > 0:
        positive_flags.append("추세선 위에서 상승 기울기 유지")
    if 55 <= (rsi or 50) <= 75 and hist >= 0:
        positive_flags.append("RSI/MACD 모멘텀 유지")
    if vol_ratio20 >= 1.3 and obv.get("rising"):
        positive_flags.append("거래량과 OBV 동반 우상향")

    total = round(trend_score + momentum_score + volatility_score + flow_score, 1)
    critical = any(
        flag.startswith(("종가가 EMA20 아래", "RSI", "EMA20 이격", "ATR"))
        for flag in risk_flags
    )
    if total >= 75 and not critical:
        verdict = "종가 진입 적합"
    elif total >= 62 and len(risk_flags) <= 1:
        verdict = "조건부 진입"
    elif total >= 50 and not critical:
        verdict = "소액/관찰"
    elif critical:
        verdict = "위험"
    else:
        verdict = "보류"

    if verdict in ("종가 진입 적합", "조건부 진입"):
        phase = "상승 지속 후보"
    elif verdict == "소액/관찰":
        phase = "방향 확인 구간"
    elif verdict == "위험":
        phase = "과열 또는 추세 훼손"
    else:
        phase = "진입 보류"

    recent_high = _num(data["High"].iloc[-20:].max()) if len(data) >= 20 else _num(data["High"].max())
    recent_low = _num(data["Low"].iloc[-20:].min()) if len(data) >= 20 else _num(data["Low"].min())
    target_3 = price * 1.03
    target_5 = price * 1.05
    stop_5 = price * 0.95
    atr_stop = price - _num(atr.get("atr")) * 1.2 if atr else stop_5

    return {
        "strategy": "close_to_next_morning",
        "score": total,
        "stars": _star_text(total),
        "verdict": verdict,
        "current_phase": phase,
        "risk_flags": risk_flags,
        "positive_flags": positive_flags,
        "axes": {
            "trend": {
                "score": round(trend_score, 1),
                "max": 30,
                "label": "우위" if trend_score >= 22 else "중립" if trend_score >= 14 else "약함",
                "notes": trend_notes[:4],
                "ema20": round(ema20, 0),
                "ema50": round(ema50, 0) if ema50 else None,
                "ema200": round(ema200, 0) if ema200 else None,
                "dist_ema20_pct": round(dist_ema20_pct, 2),
            },
            "momentum": {
                "score": round(momentum_score, 1),
                "max": 25,
                "label": "우위" if momentum_score >= 18 else "중립" if momentum_score >= 11 else "약함",
                "notes": momentum_notes[:4],
                "rsi": rsi,
                "macd": macd,
            },
            "volatility": {
                "score": round(volatility_score, 1),
                "max": 20,
                "label": "양호" if volatility_score >= 14 else "주의" if volatility_score >= 8 else "위험",
                "notes": volatility_notes[:4],
                "bollinger": bb,
                "atr": atr,
            },
            "volume_flow": {
                "score": round(flow_score, 1),
                "max": 25,
                "label": "우위" if flow_score >= 18 else "중립" if flow_score >= 10 else "약함",
                "notes": flow_notes[:4],
                "volume_ratio5": round(vol_ratio5, 2),
                "volume_ratio20": round(vol_ratio20, 2),
                "obv": obv,
                "vwap20": round(vwap20, 0) if vwap20 else None,
            },
        },
        "levels": {
            "entry_price": round(price, 0),
            "target_3pct": round(target_3, 0),
            "target_5pct": round(target_5, 0),
            "stop_5pct": round(stop_5, 0),
            "atr_stop": round(atr_stop, 0),
            "support_ema20": round(ema20, 0) if ema20 else None,
            "support_recent_low": round(recent_low, 0) if recent_low else None,
            "resistance_20d_high": round(recent_high, 0) if recent_high else None,
        },
        "raw": {
            "price": round(price, 2),
            "day_change_pct": round(day_change_pct, 2),
            "dist_ema20_pct": round(dist_ema20_pct, 2),
            "atr_pct": atr_pct,
        },
    }


def format_overnight_card(analysis: dict) -> str:
    """텔레그램/AI 프롬프트에 넣기 쉬운 짧은 4축 기술분석 카드."""
    if not analysis or not analysis.get("axes"):
        return "📊 [오버나이트 4축 기술분석]\n- 데이터 부족"

    axes = analysis.get("axes", {})
    levels = analysis.get("levels", {})
    risks = analysis.get("risk_flags") or ["특이 위험 없음"]
    positives = analysis.get("positive_flags") or ["강한 우위 신호 부족"]

    def axis_line(key: str, title: str) -> str:
        axis = axes.get(key, {})
        notes = ", ".join(axis.get("notes", [])[:2]) or axis.get("label", "-")
        return f"- {title}: {axis.get('score', 0)}/{axis.get('max', 0)} | {axis.get('label', '-')} | {notes}"

    def price_text(key: str) -> str:
        value = _num(levels.get(key), 0.0)
        return f"{value:,.0f}원" if value > 0 else "N/A"

    return "\n".join(
        [
            "📊 [오버나이트 4축 기술분석]",
            f"- 현재 국면: {analysis.get('current_phase')} / 판단: {analysis.get('verdict')} {analysis.get('stars')}",
            f"- 종가 진입 점수: {analysis.get('score')}/100",
            axis_line("trend", "추세"),
            axis_line("momentum", "모멘텀"),
            axis_line("volatility", "변동성"),
            axis_line("volume_flow", "거래량/수급"),
            f"- 매매 기준: 진입 {price_text('entry_price')} / +3% {price_text('target_3pct')} / +5% {price_text('target_5pct')} / -5% {price_text('stop_5pct')}",
            f"- 핵심 관찰: {positives[0]}",
            f"- 리스크: {risks[0]}",
        ]
    )
