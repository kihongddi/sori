"""시장 후보 수집. 과거 시뮬레이션 실행 코드는 가져오지 않는다."""
from __future__ import annotations
import logging
from datetime import date
from functools import lru_cache
import pandas as pd
from stock.data import get_ohlcv_as_of
logger = logging.getLogger("sori.stock.market_candidates")

@lru_cache(maxsize=1)
def krx_marcap_universe(n: int = 200) -> tuple[str, ...]:
    """시총 상위 종목 코드(6자리). FDR 실패 시 소수 대형주로 폴백."""
    try:
        import FinanceDataReader as fdr

        df = fdr.StockListing("KRX-MARCAP")
        codes = df.nlargest(n * 2, "Marcap")["Code"].astype(str).str.zfill(6).tolist()[:n]
        return tuple(codes)
    except Exception as e:
        logger.warning("KRX-MARCAP 로드 실패: %s — 기본 유니버스", e)
        return ("005930", "000660", "373220", "207940", "005380", "035420", "000270", "035720")


def build_momentum_candidates_for_date(
    as_of: date,
    universe: tuple[str, ...],
    *,
    min_change_pct: float = 2.0,
    max_candidates: int = 45,
    max_scan: int = 140,
    diagnostics: bool = False,
) -> tuple[list[dict], dict | None]:
    """
    Build a broad daily candidate pool for the 15:00 swing engine.

    This keeps the old momentum bucket but also includes high-liquidity,
    pullback, cooled-off prior strength, and leader-like candidates so the
    selector is not forced to choose only from already-hot theme stocks.
    """
    records: list[dict] = []
    diag: dict | None = (
        {
            "rule": "broad_daily_swing_candidates",
            "min_change_pct": min_change_pct,
            "max_scan": max_scan,
            "max_candidates": max_candidates,
            "as_of": as_of.isoformat(),
            "source_counts": {},
            "scanned": [],
        }
        if diagnostics
        else None
    )
    for code in universe[:max_scan]:
        df = get_ohlcv_as_of(code, as_of, lookback=80)
        if df is None or len(df) < 2:
            if diag is not None:
                diag["scanned"].append(
                    {"code": code, "result": "insufficient_bars", "bars": 0 if df is None else len(df)}
                )
            continue
        ts = df.index[-1]
        last_d = pd.Timestamp(ts).date()
        if last_d != as_of:
            if diag is not None:
                diag["scanned"].append(
                    {
                        "code": code,
                        "result": "last_bar_not_as_of",
                        "last_bar_date": last_d.isoformat(),
                        "expected": as_of.isoformat(),
                    }
                )
            continue
        prev_close = float(df.iloc[-2]["Close"])
        last = df.iloc[-1]
        close_d = float(last["Close"])
        volume = float(last["Volume"] or 0)
        if prev_close <= 0:
            if diag is not None:
                diag["scanned"].append({"code": code, "result": "bad_prev_close", "prev_close": prev_close})
            continue
        pch = (close_d - prev_close) / prev_close * 100.0
        avg20_vol = float(df["Volume"].iloc[-21:-1].mean()) if len(df) >= 21 else float(df["Volume"].mean())
        volume_ratio = round(volume / avg20_vol, 4) if avg20_vol > 0 else 0.0
        trading_value = close_d * volume if close_d > 0 and volume > 0 else 0.0
        ma5 = float(df["Close"].rolling(5).mean().iloc[-1]) if len(df) >= 5 else close_d
        ma20 = float(df["Close"].rolling(20).mean().iloc[-1]) if len(df) >= 20 else close_d
        high20 = float(df["High"].iloc[-20:].max()) if len(df) >= 20 else float(df["High"].max())
        near_high_pct = round((high20 - close_d) / high20 * 100.0, 4) if high20 > 0 else 0.0
        day_range = float(last["High"]) - float(last["Low"])
        close_position = round((close_d - float(last["Low"])) / day_range * 100.0, 4) if day_range > 0 else 50.0
        prev_gain = 0.0
        if len(df) >= 3:
            before_prev_close = float(df.iloc[-3]["Close"] or 0)
            if before_prev_close > 0:
                prev_gain = (prev_close - before_prev_close) / before_prev_close * 100.0

        rec = {
            "code": str(code).zfill(6),
            "prev_close": prev_close,
            "as_of_close": close_d,
            "pct_vs_prev_close": round(pch, 4),
            "prev_day_pct": round(prev_gain, 4),
            "trading_value": round(trading_value, 4),
            "volume_ratio20": volume_ratio,
            "ma5": round(ma5, 4),
            "ma20": round(ma20, 4),
            "near_high_pct": near_high_pct,
            "close_position_pct": close_position,
            "trend_up": close_d >= ma20 * 0.98 and ma5 >= ma20 * 0.98,
        }
        records.append(rec)
        if diag is not None:
            diag["scanned"].append(
                {
                    "code": code,
                    "result": "scanned",
                    "prev_close": prev_close,
                    "as_of_close": close_d,
                    "pct_vs_prev_close": round(pch, 4),
                    "prev_day_pct": round(prev_gain, 4),
                    "trading_value": round(trading_value, 0),
                    "volume_ratio20": volume_ratio,
                    "near_high_pct": near_high_pct,
                }
            )

    by_code: dict[str, dict] = {}
    source_counts: dict[str, int] = {}
    labels = {
        "leader": "주도주",
        "pullback": "눌림목",
        "cooldown": "전일강세식힘",
        "large_value": "거래대금상위",
        "momentum": "모멘텀",
    }

    def _add(rec: dict, source: str) -> None:
        if len(by_code) >= max_candidates and rec["code"] not in by_code:
            return
        code = rec["code"]
        label = labels.get(source, source)
        existing = by_code.get(code)
        detail = {
            "source": source,
            "label": label,
            "trading_value": rec["trading_value"],
            "volume_ratio20": rec["volume_ratio20"],
            "near_high_pct": rec["near_high_pct"],
            "prev_day_pct": rec["prev_day_pct"],
            "pct_vs_prev_close": rec["pct_vs_prev_close"],
        }
        if existing is None:
            by_code[code] = {
                "stock_code": code,
                "name": code,
                "theme": "",
                "theme_diff": 0.0,
                "theme_score": 0.0,
                "theme_rank": 0,
                "stock_diff": round(rec["pct_vs_prev_close"], 2),
                "candidate_source": source,
                "candidate_sources": [source],
                "candidate_source_labels": [label],
                "candidate_source_details": [detail],
                "_momentum": {
                    "prev_close": rec["prev_close"],
                    "as_of_close": rec["as_of_close"],
                    "pct_vs_prev_close": rec["pct_vs_prev_close"],
                    "prev_day_pct": rec["prev_day_pct"],
                },
            }
        else:
            if source not in existing["candidate_sources"]:
                existing["candidate_sources"].append(source)
                existing["candidate_source_labels"].append(label)
                existing["candidate_source_details"].append(detail)
        source_counts[source] = source_counts.get(source, 0) + 1

    leader_pool = [
        r for r in records
        if 2.0 <= r["pct_vs_prev_close"] <= 10.0
        and r["trading_value"] >= 50_000_000_000
        and r["volume_ratio20"] >= 1.0
        and (r["near_high_pct"] <= 3.0 or r["close_position_pct"] >= 65.0)
    ]
    pullback_pool = [
        r for r in records
        if -3.5 <= r["pct_vs_prev_close"] <= 2.5
        and r["trend_up"]
        and r["trading_value"] >= 30_000_000_000
        and r["volume_ratio20"] >= 0.5
        and 1.0 <= r["near_high_pct"] <= 12.0
    ]
    cooldown_pool = [
        r for r in records
        if r["prev_day_pct"] >= 4.0
        and -4.0 <= r["pct_vs_prev_close"] <= 3.0
        and r["trend_up"]
        and r["trading_value"] >= 30_000_000_000
    ]
    large_value_pool = [
        r for r in records
        if -3.0 <= r["pct_vs_prev_close"] <= 9.0
        and r["trading_value"] >= 100_000_000_000
        and r["volume_ratio20"] >= 0.5
    ]
    momentum_pool = [
        r for r in records
        if r["pct_vs_prev_close"] >= min_change_pct
    ]

    ranked_sources = (
        ("leader", sorted(leader_pool, key=lambda x: (x["pct_vs_prev_close"], x["trading_value"]), reverse=True), 15),
        ("pullback", sorted(pullback_pool, key=lambda x: (x["trading_value"], -abs(x["pct_vs_prev_close"])), reverse=True), 12),
        ("cooldown", sorted(cooldown_pool, key=lambda x: (x["prev_day_pct"], x["trading_value"]), reverse=True), 10),
        ("large_value", sorted(large_value_pool, key=lambda x: x["trading_value"], reverse=True), 15),
        ("momentum", sorted(momentum_pool, key=lambda x: x["pct_vs_prev_close"], reverse=True), 20),
    )
    for source, pool, limit in ranked_sources:
        for rec in pool[:limit]:
            _add(rec, source)

    out = list(by_code.values())
    priority = {"leader": 0, "pullback": 1, "cooldown": 2, "large_value": 3, "momentum": 4}
    out.sort(
        key=lambda x: (
            priority.get(str(x.get("candidate_source")), 99),
            -float((x.get("_momentum") or {}).get("pct_vs_prev_close") or 0.0),
        )
    )
    if diag is not None:
        diag["source_counts"] = source_counts
        diag["candidate_count"] = len(out)
    return out, diag
