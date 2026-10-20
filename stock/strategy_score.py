"""V2 참고 점수표: 수급·퀀트·테마·가격 위험만 계산한다."""

BASE_WEIGHTS = {"flow": 25.0, "quant": 5.0, "theme": 50.0}
RISK_WEIGHT = 20.0
OPTIMIZED_WEIGHTS = {**BASE_WEIGHTS, "risk": RISK_WEIGHT}


def normalize_weights(adaptive: dict | None = None) -> dict:
    adaptive = adaptive or {}
    weighted = {
        key: value * float(adaptive.get(key, 1.0) or 1.0)
        for key, value in BASE_WEIGHTS.items()
    }
    weighted["risk"] = RISK_WEIGHT * float(adaptive.get("risk", 1.0) or 1.0)
    return weighted


def score_factors(stock: dict) -> dict:
    """최적화에 쓰는 가중치 적용 전 요인을 반환한다."""
    volume_ratio = float(stock.get("volume_ratio20", 0) or 0)
    raw_strength = stock.get("execution_strength")
    strength = float(raw_strength) if raw_strength is not None else 50.0
    foreign = float(stock.get("inv_foreign", 0) or 0)
    institution = float(stock.get("inv_inst", 0) or 0)
    flow = (
        min(1.0, volume_ratio / 3.0) * 0.45
        + min(1.0, strength / 100.0) * 0.35
        + (0.2 if foreign > 0 and institution > 0 else 0.08 if foreign > 0 or institution > 0 else 0.0)
    )
    flow = max(0.0, min(1.0, flow))

    overnight_score = stock.get("overnight_score")
    if overnight_score is not None:
        quant = max(0.0, min(1.0, float(overnight_score or 0) / 100.0))
    else:
        rsi = float(stock.get("rsi", 50) or 50)
        above_ma5 = 1.0 if stock.get("above_ma5", True) else 0.0
        if 50 <= rsi <= 70:
            rsi_factor = 1.0
        elif 70 < rsi <= 75:
            rsi_factor = 0.65
        elif rsi < 40:
            rsi_factor = 0.55
        else:
            rsi_factor = 0.35
        quant = rsi_factor * 0.7 + above_ma5 * 0.3
    quant = max(0.0, min(1.0, quant))

    theme_diff = min(float(stock.get("theme_diff", 0) or 0), 4.0)
    stock_diff = float(stock.get("stock_diff", 0) or 0)
    catchup_gap = float(stock.get("catchup_gap", 0) or 0)
    theme = (
        min(1.0, max(0.0, theme_diff / 6.0)) * 0.35
        + min(1.0, max(0.0, stock_diff / 8.0)) * 0.35
        + min(1.0, max(0.0, catchup_gap / 8.0)) * 0.30
    )
    theme = max(0.0, min(1.0, theme))

    risk_points = -3.0 if stock_diff >= 20 else 0.0
    return {
        "flow": round(flow, 6),
        "quant": round(quant, 6),
        "theme": round(theme, 6),
        "risk": round(risk_points / 15.0, 6),
        "risk_points": risk_points,
    }


def score_from_factors(factors: dict, weights: dict) -> float:
    return round(sum(
        float(factors.get(key, 0.0) or 0.0) * float(weights.get(key, 0.0) or 0.0)
        for key in ("flow", "quant", "theme", "risk")
    ), 6)


def score_stock_with_weights(stock: dict, weights: dict) -> dict:
    factors = score_factors(stock)
    return {
        "total": round(score_from_factors(factors, weights), 4),
        "weights": {key: float(weights.get(key, 0.0) or 0.0) for key in ("flow", "quant", "theme", "risk")},
        "factors": factors,
    }


def score_stock(stock: dict, adaptive: dict | None = None) -> dict:
    weights = normalize_weights(adaptive)
    factors = score_factors(stock)
    components = {
        key: max(0.0, min(weights[key], weights[key] * factors[key]))
        for key in ("flow", "quant", "theme")
    }
    risk = max(-weights["risk"], min(0.0, weights["risk"] * factors["risk"]))
    return {
        "total": round(sum(components.values()) + risk, 1),
        **{key: round(value, 1) for key, value in components.items()},
        "risk": round(risk, 1),
        "weights": {key: round(float(weights[key]), 4) for key in ("flow", "quant", "theme", "risk")},
        "factors": factors,
    }
