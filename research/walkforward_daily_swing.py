# stock/walkforward_daily_swing.py
# 매 거래일 '15시 추천 한 번'을 가정한 워크포워드: JSON(있으면) → 없으면 일봉 모멘텀 후보 + screen_stocks(as_of).

from __future__ import annotations


import json
import logging
import math
import os
import time
from copy import deepcopy
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd

from stock.backtest import _eval_t1_prices_for_rec, _next_weekday, _result_outcome
from stock.data import _norm_stk_cd, get_ohlcv_as_of
from stock.screener import screen_stocks
from stock.trade_review import estimated_domestic_net_return_pct
from scheduler.state import load_daily_recommendations
from utils.market_calendar import is_market_day

logger = logging.getLogger("sori.research.walkforward_daily_swing")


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


def json_sanitize(x: Any) -> Any:
    """JSON 직렬화 가능한 형태로 정리(보고서용)."""
    if x is None:
        return None
    if isinstance(x, (bool, str)):
        return x
    if isinstance(x, int) and not isinstance(x, bool):
        return x
    if isinstance(x, float):
        if math.isnan(x) or math.isinf(x):
            return None
        return float(x)
    if isinstance(x, (date, datetime)):
        return x.isoformat() if hasattr(x, "isoformat") else str(x)
    if isinstance(x, dict):
        return {str(k): json_sanitize(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [json_sanitize(v) for v in x]
    try:
        import numpy as np

        if isinstance(x, (np.integer,)):
            return int(x)
        if isinstance(x, (np.floating,)):
            v = float(x)
            return None if math.isnan(v) or math.isinf(v) else v
        if isinstance(x, np.ndarray):
            return json_sanitize(x.tolist())
    except Exception:
        pass
    return str(x)


def ohlcv_tail_as_dicts(code: str, as_of: date, *, lookback: int = 90, tail: int = 8) -> list[dict]:
    """as_of 이전까지 잘린 일봉 꼬리 tail개를 표·JSON용 dict 목록으로."""
    df = get_ohlcv_as_of(_norm_stk_cd(code), as_of, lookback=lookback)
    if df is None or df.empty:
        return []
    tail_df = df.tail(max(1, tail))
    out: list[dict] = []
    for idx, row in tail_df.iterrows():
        d = pd.Timestamp(idx).date().isoformat()
        out.append(
            {
                "date": d,
                "Open": float(row["Open"]),
                "High": float(row["High"]),
                "Low": float(row["Low"]),
                "Close": float(row["Close"]),
                "Volume": float(row["Volume"]),
            }
        )
    return out


def iter_krx_market_days(since: date, until: date):
    d = since
    while d <= until:
        if is_market_day(datetime.combine(d, datetime.min.time())):
            yield d
        d += timedelta(days=1)








def picks_from_daily_json(store: dict, d: date) -> list[dict] | None:
    block = store.get(d.isoformat())
    if not block:
        return None
    items = block.get("items") or []
    if not items:
        return None
    return list(items)


def _entry_for_pick(item: dict, d: date, source: str) -> float:
    v = float(
        item.get("entry_price_locked")
        or item.get("current_price")
        or item.get("close_price")
        or 0
    )
    if v > 0:
        return v
    if source != "json":
        code = _norm_stk_cd(str(item.get("stock_code") or ""))
        if code:
            df = get_ohlcv_as_of(code, d, lookback=20)
            if df is not None and not df.empty:
                return float(df.iloc[-1]["Close"])
    return 0.0


def simulate_trading_day(
    d: date,
    *,
    json_store: dict,
    universe: tuple[str, ...],
    mode: str = "merged",
) -> tuple[list[dict], str, dict]:
    """
    한 거래일 d에 대해 '그날 추천' 후보를 만들고 T+1 채점까지 수행.
    반환: (행 목록, 소스 태그, 일별 메타)
    """
    picks: list[dict] = []
    src = "empty"
    day_meta: dict[str, Any] = {"rec_date": d.isoformat(), "json_block": None, "screen_meta": None}

    json_block = json_store.get(d.isoformat()) if isinstance(json_store, dict) else None
    if json_block:
        day_meta["json_block"] = {
            "created_at": json_block.get("created_at"),
            "item_count": len(json_block.get("items") or []),
        }

    buckets: dict | None = None
    mom_diag: dict | None = None

    if mode in ("merged", "json_only"):
        jp = picks_from_daily_json(json_store, d)
        if jp:
            picks = jp
            src = "json"

    if not picks and mode in ("merged", "screen_only"):
        cand, mom_diag = build_momentum_candidates_for_date(
            d, universe, diagnostics=True
        )
        day_meta["momentum_diagnostics"] = mom_diag
        if cand:
            buckets = screen_stocks(
                cand,
                main_top_n=5,
                high_risk_top_n=3,
                as_of=d,
                use_adaptive_weights=False,
            )
            picks = (buckets.get("main") or [])[:5] + (buckets.get("high_risk") or [])[:3]
            src = "screen"
            day_meta["screen_meta"] = {
                "momentum_diagnostics": mom_diag,
                "bucket_counts": {
                    "main": len(buckets.get("main") or []),
                    "high_risk": len(buckets.get("high_risk") or []),
                    "ultra_high_risk": len(buckets.get("ultra_high_risk") or []),
                    "filtered_out": len(buckets.get("filtered_out") or []),
                },
                "picked_cap": {"main_top": 5, "high_risk_top": 3},
                "picked_n": len(picks),
                "screen_stocks_kwargs": {
                    "as_of": d.isoformat(),
                    "use_adaptive_weights": False,
                    "main_top_n": 5,
                    "high_risk_top_n": 3,
                },
                "filtered_out_sample": json_sanitize((buckets.get("filtered_out") or [])[:20]),
            }

    if not picks:
        return [], "empty", day_meta

    eval_d = _next_weekday(d)
    rows: list[dict] = []
    for item in picks:
        code = _norm_stk_cd(str(item.get("stock_code") or ""))
        raw_pick = json_sanitize(deepcopy(item))
        if not code:
            rows.append(
                {
                    "rec_date": d.isoformat(),
                    "stock_code": "",
                    "source": src,
                    "outcome": "스킵",
                    "return_pct": None,
                    "note": "no_stock_code",
                    "detail": {"pick_snapshot": raw_pick, "day_meta": day_meta},
                }
            )
            continue
        entry = _entry_for_pick(item, d, src)
        entry_trace = {
            "final_entry_price": entry,
            "from_entry_price_locked": item.get("entry_price_locked"),
            "from_current_price": item.get("current_price"),
            "from_close_price": item.get("close_price"),
            "source_tag": src,
        }
        if entry <= 0:
            rows.append(
                {
                    "rec_date": d.isoformat(),
                    "stock_code": code,
                    "source": src,
                    "outcome": "스킵",
                    "return_pct": None,
                    "note": "no_entry",
                    "detail": {
                        "pick_snapshot": raw_pick,
                        "entry_trace": entry_trace,
                        "ohlcv_rec_tail": ohlcv_tail_as_dicts(code, d, tail=8),
                        "eval_date": eval_d.isoformat(),
                        "day_meta": day_meta,
                    },
                }
            )
            continue
        rec = SimpleNamespace(
            stock_code=code,
            stock_name=str(item.get("name") or code),
            entry_price=entry,
            rec_date=d.isoformat(),
        )
        ev = _eval_t1_prices_for_rec(rec, eval_d, d.isoformat(), ohlcv_as_of=eval_d)
        if not ev:
            rows.append(
                {
                    "rec_date": d.isoformat(),
                    "stock_code": code,
                    "source": src,
                    "outcome": "스킵",
                    "return_pct": None,
                    "note": "t1_eval_none",
                    "detail": {
                        "pick_snapshot": raw_pick,
                        "entry_trace": entry_trace,
                        "ohlcv_rec_tail": ohlcv_tail_as_dicts(code, d, tail=8),
                        "ohlcv_eval_tail": ohlcv_tail_as_dicts(code, eval_d, tail=5),
                        "eval_date": eval_d.isoformat(),
                        "day_meta": day_meta,
                    },
                }
            )
            continue
        gross_return = float(ev.get("t1_return") or 0)
        net_return = estimated_domestic_net_return_pct(
            gross_return,
            market_tag=ev.get("market_tag") or "[KRX]",
            trade_date=eval_d,
        )
        oc = _result_outcome(net_return, ev.get("hit_stop"))
        detail = {
            "eval_date": eval_d.isoformat(),
            "pick_snapshot": raw_pick,
            "entry_trace": entry_trace,
            "ohlcv_rec_tail": ohlcv_tail_as_dicts(code, d, tail=10),
            "ohlcv_eval_tail": ohlcv_tail_as_dicts(code, eval_d, tail=10),
            "t1_eval": json_sanitize(dict(ev)),
            "t1_rule_note": (
                "T+1 09:00~09:10 매도 기준, 09:00~10:00 리스크 참고; "
                "진입가=추천일 entry; -5% 저가는 승패가 아닌 위험 표시로만 사용"
            ),
            "day_meta": day_meta,
        }
        rows.append(
            {
                "rec_date": d.isoformat(),
                "stock_code": code,
                "stock_name": str(item.get("name") or code),
                "bucket": str(item.get("bucket") or ""),
                "source": src,
                "outcome": oc,
                "gross_return_pct": gross_return,
                "return_pct": net_return,
                "hit_stop": int(ev.get("hit_stop") or 0),
                "detail": detail,
            }
        )
    return rows, src, day_meta


def run_daily_swing_walkforward(
    since: date,
    until: date,
    *,
    mode: str = "merged",
    universe_size: int = 200,
    prefer_kiwoom_ohlcv: bool = False,
    kiwoom_min_interval_sec: float = 1.0,
) -> dict[str, Any]:
    """
    워크포워드는 종목·일자마다 일봉을 자주 읽어 키움 ka10081에 연속으로 걸리기 쉽다.
    기본은 환경변수 SORI_WALKFORWARD_OHLCV=pykrx 로 일봉만 키움을 건너뛴다(종료 시 원복).
    키움 일봉을 꼭 쓰려면 prefer_kiwoom_ohlcv=True + kiwoom_min_interval_sec 를 크게.
    """
    prev_ohlcv_env = os.environ.get("SORI_WALKFORWARD_OHLCV")
    saved_ki_interval: float | None = None
    kapi = None
    try:
        try:
            from stock import kiwoom_api as kapi
        except Exception:
            kapi = None
        if kapi is not None and kapi.is_configured():
            saved_ki_interval = kapi.get_rest_call_min_interval()
            kapi.set_rest_call_min_interval(float(kiwoom_min_interval_sec))

        if not prefer_kiwoom_ohlcv:
            os.environ["SORI_WALKFORWARD_OHLCV"] = "pykrx"
            logger.info(
                "워크포워드: 일봉은 공개 시세(pykrx) 우선 — 키움 일봉(ka10081) 폭주를 피합니다. "
                "키움만 쓰려면 prefer_kiwoom_ohlcv=True."
            )
        else:
            os.environ.pop("SORI_WALKFORWARD_OHLCV", None)
            logger.warning(
                "워크포워드: 키움 일봉 사용 — 요청 제한(429)에 걸리기 쉽습니다. "
                "kiwoom_min_interval_sec를 1.2~2.0초 등으로 올려 보세요."
            )

        json_store = load_daily_recommendations()
        universe = krx_marcap_universe(universe_size)
        all_rows: list[dict] = []
        per_day: list[dict] = []
        for d in iter_krx_market_days(since, until):
            day_rows, tag, day_meta = simulate_trading_day(
                d, json_store=json_store, universe=universe, mode=mode
            )
            per_day.append(
                {
                    "date": d.isoformat(),
                    "source": tag,
                    "n_picks": len(day_rows),
                    "meta": json_sanitize(day_meta),
                }
            )
            all_rows.extend(day_rows)

        judged = [r for r in all_rows if r.get("outcome") in ("승", "패") or r.get("return_pct") is not None]
        total_j = len(judged)
        wins = sum(1 for r in judged if r.get("outcome") == "승")
        losses = total_j - wins
        stop_touches = sum(1 for r in judged if r.get("hit_stop"))
        skips = len(all_rows) - total_j

        ohlcv_mode = "kiwoom_preferred" if prefer_kiwoom_ohlcv else "pykrx_preferred"
        return {
            "since": since.isoformat(),
            "until": until.isoformat(),
            "mode": mode,
            "universe_size": universe_size,
            "prefer_kiwoom_ohlcv": prefer_kiwoom_ohlcv,
            "kiwoom_min_interval_sec": float(kiwoom_min_interval_sec),
            "report": {
                "format_version": "walkforward_daily_swing_detail_v1",
                "daily_recommendations_json": "data/daily_recommendations.json",
                "merged_rule": "거래일마다 JSON 해당 키가 있으면 그 items로 채점; 없으면 모멘텀 후보+screen_stocks(as_of, adaptive_off)",
                "t1_eval_reference": "stock.backtest._eval_t1_prices_for_rec (09:00~10:00 분봉 우선)",
                "next_trading_day": "stock.backtest._next_weekday (토일만 스킵, 공휴일 미반영)",
                "walkforward_ohlcv": ohlcv_mode,
                "SORI_WALKFORWARD_OHLCV": os.environ.get("SORI_WALKFORWARD_OHLCV"),
            },
            "trading_days": len(per_day),
            "picks_total": len(all_rows),
            "judged_total": total_j,
            "wins": wins,
            "losses": losses,
            "liquidations": 0,
            "stop_touches": stop_touches,
            "skips": skips,
            "win_rate_pct": round(wins / total_j * 100, 1) if total_j else 0.0,
            "per_day": per_day,
            "rows": all_rows,
        }
    finally:
        if prev_ohlcv_env is None:
            os.environ.pop("SORI_WALKFORWARD_OHLCV", None)
        else:
            os.environ["SORI_WALKFORWARD_OHLCV"] = prev_ohlcv_env
        if kapi is not None and kapi.is_configured() and saved_ki_interval is not None:
            kapi.set_rest_call_min_interval(saved_ki_interval)


def _pct(new: float, old: float) -> float:
    return (new / old - 1.0) * 100.0 if old else 0.0


def _daily_bar_for_date(code: str, d: date) -> dict[str, float] | None:
    df = get_ohlcv_as_of(_norm_stk_cd(code), d, lookback=30)
    if df is None or df.empty:
        return None
    last_d = pd.Timestamp(df.index[-1]).date()
    if last_d != d:
        return None
    row = df.iloc[-1]
    return {
        "open": float(row["Open"]),
        "high": float(row["High"]),
        "low": float(row["Low"]),
        "close": float(row["Close"]),
        "volume": float(row["Volume"]),
    }


def _condition_label(row: dict) -> str:
    snap = (row.get("detail") or {}).get("pick_snapshot") or {}
    source = row.get("source") or "unknown"
    bucket = row.get("bucket") or snap.get("bucket") or "unknown"
    diff = float(snap.get("stock_diff") or 0)
    if diff >= 20:
        move = "당일 +20% 이상"
    elif diff >= 15:
        move = "당일 +15~20%"
    elif diff >= 7:
        move = "당일 +7~15%"
    elif diff >= 2:
        move = "당일 +2~7%"
    else:
        move = "당일 +2% 미만"
    return f"{source}/{bucket}/{move}"


def _close_trade_metrics_for_row(row: dict) -> dict | None:
    code = _norm_stk_cd(str(row.get("stock_code") or ""))
    if not code:
        return None
    try:
        rec_d = date.fromisoformat(str(row.get("rec_date"))[:10])
    except Exception:
        return None
    eval_s = ((row.get("detail") or {}).get("eval_date") or "").strip()
    try:
        eval_d = date.fromisoformat(eval_s[:10]) if eval_s else _next_weekday(rec_d)
    except Exception:
        eval_d = _next_weekday(rec_d)

    rec_bar = _daily_bar_for_date(code, rec_d)
    eval_bar = _daily_bar_for_date(code, eval_d)
    if not rec_bar or not eval_bar:
        return None

    entry_close = float(rec_bar["close"])
    next_open = float(eval_bar["open"])
    t1_eval = ((row.get("detail") or {}).get("t1_eval") or {})
    morning_high = float(t1_eval.get("t1_high") or eval_bar["high"])
    morning_low = float(t1_eval.get("t1_low") or eval_bar["low"])

    gross_open_return = _pct(next_open, entry_close)
    open_return = estimated_domestic_net_return_pct(
        gross_open_return,
        market_tag="[KRX]",
        trade_date=eval_d,
    )
    high_potential = _pct(morning_high, entry_close)
    low_risk = _pct(morning_low, entry_close)
    return {
        "entry_close": round(entry_close, 4),
        "next_open": round(next_open, 4),
        "next_open_gross_return_pct": round(gross_open_return, 4),
        "next_open_return_pct": round(open_return, 4),
        "morning_high": round(morning_high, 4),
        "morning_low": round(morning_low, 4),
        "morning_high_potential_pct": round(high_potential, 4),
        "morning_low_risk_pct": round(low_risk, 4),
        "hit_3pct": high_potential >= 3.0,
        "hit_5pct": high_potential >= 5.0,
        "touch_minus_5pct": low_risk <= -5.0,
        "condition": _condition_label(row),
        "eval_date": eval_d.isoformat(),
    }


def _return_stats(values: list[float]) -> dict:
    if not values:
        return {
            "trade_count": 0,
            "win_rate_pct": 0.0,
            "avg_return_pct": 0.0,
            "cumulative_simple_return_pct": 0.0,
        }
    wins = sum(1 for v in values if v > 0)
    return {
        "trade_count": len(values),
        "win_rate_pct": round(wins / len(values) * 100.0, 2),
        "avg_return_pct": round(sum(values) / len(values), 4),
        "cumulative_simple_return_pct": round(sum(values), 4),
    }


def _condition_extremes(rows: list[dict], key_path: tuple[str, ...]) -> dict:
    groups: dict[str, list[float]] = {}
    for row in rows:
        cur: Any = row
        for key in key_path:
            cur = cur.get(key, {}) if isinstance(cur, dict) else {}
        if not isinstance(cur, (int, float)):
            continue
        label = _condition_label(row)
        groups.setdefault(label, []).append(float(cur))
    ranked = [
        {"condition": k, "count": len(v), "avg_return_pct": round(sum(v) / len(v), 4)}
        for k, v in groups.items()
        if v
    ]
    ranked.sort(key=lambda x: (x["avg_return_pct"], x["count"]), reverse=True)
    return {
        "best": ranked[0] if ranked else None,
        "worst": ranked[-1] if ranked else None,
        "all": ranked,
    }


def run_backtest_comparison(
    since: date,
    until: date,
    *,
    mode: str = "merged",
    universe_size: int = 120,
    prefer_kiwoom_ohlcv: bool = False,
    kiwoom_min_interval_sec: float = 1.0,
) -> dict[str, Any]:
    """기존 T+1 평가와 종가매수→다음날 시가매도 기준을 같은 픽으로 비교."""
    wf = run_daily_swing_walkforward(
        since,
        until,
        mode=mode,
        universe_size=universe_size,
        prefer_kiwoom_ohlcv=prefer_kiwoom_ohlcv,
        kiwoom_min_interval_sec=kiwoom_min_interval_sec,
    )
    rows = list(wf.get("rows") or [])
    for row in rows:
        metrics = _close_trade_metrics_for_row(row)
        if metrics:
            row["close_trade"] = metrics

    judged = [r for r in rows if r.get("outcome") in ("승", "패") or r.get("return_pct") is not None]
    existing_returns = [float(r.get("return_pct") or 0) for r in judged]
    close_rows = [r for r in rows if isinstance(r.get("close_trade"), dict)]
    close_returns = [float(r["close_trade"].get("next_open_return_pct") or 0) for r in close_rows]
    high_potentials = [float(r["close_trade"].get("morning_high_potential_pct") or 0) for r in close_rows]
    low_risks = [float(r["close_trade"].get("morning_low_risk_pct") or 0) for r in close_rows]

    close_stats = _return_stats(close_returns)
    close_stats.update(
        {
            "max_possible_avg_pct": round(sum(high_potentials) / len(high_potentials), 4)
            if high_potentials
            else 0.0,
            "worst_window_avg_pct": round(sum(low_risks) / len(low_risks), 4) if low_risks else 0.0,
            "hit_3pct_rate_pct": round(
                sum(1 for r in close_rows if r["close_trade"].get("hit_3pct")) / len(close_rows) * 100.0,
                2,
            )
            if close_rows
            else 0.0,
            "hit_5pct_rate_pct": round(
                sum(1 for r in close_rows if r["close_trade"].get("hit_5pct")) / len(close_rows) * 100.0,
                2,
            )
            if close_rows
            else 0.0,
            "touch_minus_5pct_rate_pct": round(
                sum(1 for r in close_rows if r["close_trade"].get("touch_minus_5pct")) / len(close_rows) * 100.0,
                2,
            )
            if close_rows
            else 0.0,
        }
    )

    existing_stats = _return_stats(existing_returns)
    existing_stats["win_rate_pct"] = float(wf.get("win_rate_pct") or 0.0)

    payload = {
        "since": since.isoformat(),
        "until": until.isoformat(),
        "mode": mode,
        "universe_size": universe_size,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "notes": [
            "기존 방식은 현재 SORI의 T+1 평가 규칙을 그대로 사용한다.",
            "종가매매 기준은 추천일 종가 매수 후 다음 거래일 시가 매도 수익률이다.",
            "09~10 고점/저점은 기존 T+1 분봉 평가값을 우선 사용하고, 없으면 평가일 일봉 고저로 대체한다.",
        ],
        "existing_t1": {
            **existing_stats,
            "wins": int(wf.get("wins") or 0),
            "losses": int(wf.get("losses") or 0),
            "liquidations": 0,
            "stop_touches": int(wf.get("stop_touches") or 0),
            "best_condition": _condition_extremes(judged, ("return_pct",)).get("best"),
            "worst_condition": _condition_extremes(judged, ("return_pct",)).get("worst"),
        },
        "close_to_next_open": {
            **close_stats,
            "best_condition": _condition_extremes(close_rows, ("close_trade", "next_open_return_pct")).get("best"),
            "worst_condition": _condition_extremes(close_rows, ("close_trade", "next_open_return_pct")).get("worst"),
        },
        "walkforward_summary": {
            "trading_days": wf.get("trading_days"),
            "picks_total": wf.get("picks_total"),
            "judged_total": wf.get("judged_total"),
            "skips": wf.get("skips"),
            "source_report": wf.get("report"),
        },
        "rows": rows,
    }
    return json_sanitize(payload)


def render_backtest_compare_markdown(payload: dict) -> str:
    existing = payload.get("existing_t1") or {}
    close = payload.get("close_to_next_open") or {}

    def _condition(c: dict | None) -> str:
        if not c:
            return "-"
        return f"{c.get('condition')} ({c.get('count')}건, 평균 {c.get('avg_return_pct')}%)"

    lines = [
        "# SORI 백테스트 비교",
        "",
        f"- 기간: **{payload.get('since')}** ~ **{payload.get('until')}**",
        f"- 모드: `{payload.get('mode')}` · 유니버스 {payload.get('universe_size')}개",
        f"- 생성시각: {payload.get('generated_at')}",
        "",
        "## 한눈에 비교",
        "",
        "| 기준 | 거래 수 | 승률 | 평균 수익률 | 누적 단순 수익률 | 가장 좋았던 조건 | 가장 나빴던 조건 |",
        "|---|---:|---:|---:|---:|---|---|",
        (
            f"| 기존 SORI T+1 | {existing.get('trade_count', 0)} | {existing.get('win_rate_pct', 0)}% | "
            f"{existing.get('avg_return_pct', 0)}% | {existing.get('cumulative_simple_return_pct', 0)}% | "
            f"{_condition(existing.get('best_condition'))} | {_condition(existing.get('worst_condition'))} |"
        ),
        (
            f"| 종가매수→다음날 시가매도 | {close.get('trade_count', 0)} | {close.get('win_rate_pct', 0)}% | "
            f"{close.get('avg_return_pct', 0)}% | {close.get('cumulative_simple_return_pct', 0)}% | "
            f"{_condition(close.get('best_condition'))} | {_condition(close.get('worst_condition'))} |"
        ),
        "",
        "## 09~10시 구간",
        "",
        f"- 다음날 09~10시 고점 기준 최대 가능 평균: **{close.get('max_possible_avg_pct', 0)}%**",
        f"- 다음날 09~10시 저점 기준 최악 구간 평균: **{close.get('worst_window_avg_pct', 0)}%**",
        f"- +3% 도달률: **{close.get('hit_3pct_rate_pct', 0)}%**",
        f"- +5% 도달률: **{close.get('hit_5pct_rate_pct', 0)}%**",
        f"- -5% 터치율: **{close.get('touch_minus_5pct_rate_pct', 0)}%**",
        "",
        "## 메모",
        "",
    ]
    for note in payload.get("notes") or []:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def write_backtest_compare_reports(payload: dict, output_dir: Path | None = None) -> tuple[Path, Path]:
    output_dir = output_dir or (Path(__file__).parent.parent / "data")
    output_dir.mkdir(parents=True, exist_ok=True)
    since = str(payload.get("since"))
    until = str(payload.get("until"))
    stem = f"backtest_compare_{since}_{until}"
    json_path = output_dir / f"{stem}.json"
    md_path = output_dir / f"{stem}.md"
    write_report(payload, json_path)
    _atomic_write_utf8_sig(md_path, render_backtest_compare_markdown(payload))
    return json_path, md_path


def write_report(payload: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(json_sanitize(payload), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def render_walkforward_markdown(payload: dict) -> str:
    """사람이 읽는 용도의 상세 마크다운 보고서."""
    lines: list[str] = []
    lines.append("# SORI 일자별 워크포워드 상세 보고서")
    lines.append("")
    lines.append(f"- 기간: **{payload.get('since')}** ~ **{payload.get('until')}**")
    lines.append(f"- 모드: `{payload.get('mode')}`")
    lines.append(f"- 유니버스 크기: {payload.get('universe_size')}")
    lines.append(
        f"- 요약: 거래일 {payload.get('trading_days')}일 / "
        f"픽 {payload.get('picks_total')}건 / 채점 {payload.get('judged_total')}건 / "
        f"승 {payload.get('wins')} 패 {payload.get('losses')} -5%터치 {payload.get('stop_touches')} / "
        f"스킵 {payload.get('skips')} / 승률(채점분모) {payload.get('win_rate_pct')}%"
    )
    rep = payload.get("report") or {}
    lines.append("")
    lines.append("## 판정·데이터 규칙 (고정)")
    for k, v in rep.items():
        lines.append(f"- **{k}**: {v}")
    lines.append("")
    lines.append("## 거래일별 요약 (소스·JSON 메타)")
    lines.append("")
    lines.append("| 날짜 | 소스 | 픽 수 | JSON 생성시각 | 비고 |")
    lines.append("|---|---|---:|---|---|")
    for pd in payload.get("per_day") or []:
        meta = pd.get("meta") or {}
        jb = meta.get("json_block") or {}
        ca = jb.get("created_at") or "-"
        note = ""
        sm = meta.get("screen_meta") or {}
        if sm:
            note = f"스크린 버킷 main={sm.get('bucket_counts',{}).get('main')} …"
        lines.append(f"| {pd.get('date')} | {pd.get('source')} | {pd.get('n_picks')} | {ca} | {note} |")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 종목별 전부 (선정 스냅샷 + 일봉 꼬리 + T+1 전수)")
    for row in payload.get("rows") or []:
        lines.append("")
        lines.append(
            f"### {row.get('rec_date')} — {row.get('stock_name', row.get('stock_code', '?'))} "
            f"(`{row.get('stock_code', '')}`) [{row.get('source','')}]"
        )
        lines.append(f"- **버킷**: {row.get('bucket', '-')}")
        lines.append(f"- **결과**: {row.get('outcome')} | **수익률(채점)**: {row.get('return_pct')} | **hit_stop**: {row.get('hit_stop')}")
        if row.get("note"):
            lines.append(f"- **비고**: {row.get('note')}")
        det = row.get("detail") or {}
        if not det:
            lines.append("- *(상세 없음)*")
            continue
        lines.append(f"- **평가일(T+1)**: `{det.get('eval_date')}`")
        et = det.get("entry_trace") or {}
        lines.append("- **진입가 산출**:")
        lines.append(f"  - 최종: `{et.get('final_entry_price')}`")
        for k in ("from_entry_price_locked", "from_current_price", "from_close_price"):
            if et.get(k) is not None:
                lines.append(f"  - {k}: `{et.get(k)}`")
        ps = det.get("pick_snapshot")
        if ps is not None:
            lines.append("- **선정 시점 종목 스냅샷 (스크리너/JSON 원본)**:")
            lines.append("```json")
            lines.append(json.dumps(ps, ensure_ascii=False, indent=2))
            lines.append("```")
        o1 = det.get("ohlcv_rec_tail") or []
        if o1:
            lines.append("- **추천일 기준 일봉 꼬리 (과거→당일, 숫자 그대로)**:")
            lines.append("| date | Open | High | Low | Close | Volume |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for b in o1:
                lines.append(
                    f"| {b.get('date')} | {b.get('Open')} | {b.get('High')} | {b.get('Low')} | "
                    f"{b.get('Close')} | {b.get('Volume')} |"
                )
        o2 = det.get("ohlcv_eval_tail") or []
        if o2:
            lines.append("- **평가일 기준 일봉 꼬리 (맥락용)**:")
            lines.append("| date | Open | High | Low | Close | Volume |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for b in o2:
                lines.append(
                    f"| {b.get('date')} | {b.get('Open')} | {b.get('High')} | {b.get('Low')} | "
                    f"{b.get('Close')} | {b.get('Volume')} |"
                )
        t1 = det.get("t1_eval")
        if t1:
            lines.append("- **T+1 채점 전 필드 (`_eval_t1_prices_for_rec` 반환 전부)**:")
            lines.append("```json")
            lines.append(json.dumps(t1, ensure_ascii=False, indent=2))
            lines.append("```")
        if det.get("t1_rule_note"):
            lines.append(f"- **채점 규칙 메모**: {det.get('t1_rule_note')}")
        dm = det.get("day_meta") or {}
        if dm:
            lines.append("- **그날 공통 메타 (모멘텀 스캔·스크리너 요약 등)**:")
            lines.append("```json")
            lines.append(json.dumps(json_sanitize(dm), ensure_ascii=False, indent=2))
            lines.append("```")
    lines.append("")
    return "\n".join(lines)


def _t1_chapter_stats(rows: list[dict]) -> tuple[int, int]:
    """채점된 행 기준: 분봉(09~10) 반영 건수 vs 일봉 대체 건수."""
    intr = 0
    daily = 0
    for r in rows:
        if r.get("outcome") not in ("승", "패") and r.get("return_pct") is None:
            continue
        t1 = (r.get("detail") or {}).get("t1_eval") or {}
        m = str(t1.get("mnote") or "")
        if "일봉" in m:
            daily += 1
        elif "09:00" in m or "분봉" in m:
            intr += 1
        else:
            daily += 1
    return intr, daily


def render_walkforward_brief_report(payload: dict) -> str:
    """사람이 읽는 한 장 요약(승·패 + 규칙·근거 + 거래일 한 줄). 상세 JSON/긴 MD는 시뮬용."""
    since = payload.get("since")
    until = payload.get("until")
    mode = payload.get("mode")
    rows = list(payload.get("rows") or [])
    intr, daily = _t1_chapter_stats(rows)
    total_j = int(payload.get("judged_total") or 0)

    lines: list[str] = []
    lines.append("# SORI 워크포워드 요약 (사람용)")
    lines.append("")
    lines.append(f"- 기간: **{since}** ~ **{until}** · 모드 `{mode}` · 거래일 {payload.get('trading_days', '-')}일")
    lines.append(
        f"- **결과**: 승 **{payload.get('wins')}** / 패 **{payload.get('losses')}** / -5%터치 **{payload.get('stop_touches')}** "
        f"(채점 {total_j}건 · 스킵 {payload.get('skips')}건 · 승률 {payload.get('win_rate_pct')}% )"
    )
    lines.append("")
    lines.append("## 시뮬이 따른 규칙·근거")
    lines.append("")
    lines.append(
        "1. **종가매매 T+1 채점**: 추천일에 확정한 **진입가(entry)** 를 고정하고, **다음 거래일(T+1) 09:00~09:10** 구간의 "
        "**최고가**를 매도 기준으로 승패를 판정합니다. 09:00~10:00 저점의 -5% 터치는 위험 표시로만 남깁니다."
    )
    lines.append(
        "2. **추천 후보**: merged면 `daily_recommendations.json` 에 해당 날짜 키가 있으면 그 **items** 를 그대로 쓰고, "
        "없으면 시총 상위 유니버스에서 **전일 종가 대비 당일 종가 +2% 이상** 모멘텀 후보를 만든 뒤 "
        "`screen_stocks(as_of, adaptive_off)` 로 main / high_risk 상위만 뽑습니다."
    )
    lines.append(
        "3. **‘익일 갭상 예상’과의 관계**: 위 2번은 **당일 강세·스크리너 점수** 기준입니다. "
        "**다음날 시가 갭을 따로 예측하는 모델은 아닙니다.** 갭상 기대와 겹칠 수는 있으나 동일하지 않습니다."
    )
    lines.append(
        "4. **이번 실행에서 T+1 가격 출처**: 분봉(09~10) 반영 **{0}**건 · 일봉만 **{1}**건 (채점 {2}건 중).".format(
            intr, daily, total_j
        )
    )
    rep = payload.get("report") or {}
    woh = rep.get("walkforward_ohlcv")
    if woh:
        lines.append(f"5. **일봉(후보·진입가 산출 등) 데이터 경로**: `{woh}` (워크포워드 기본은 pykrx로 키움 일봉 폭주를 피함).")
    lines.append("")
    lines.append("## 거래일별 한 줄")
    lines.append("")
    lines.append("| 날짜 | 소스 | 픽 수 | 비고 |")
    lines.append("|---|---|---:|---|")
    for pd in payload.get("per_day") or []:
        meta = pd.get("meta") or {}
        src = pd.get("source") or "-"
        note = "JSON 추천" if src == "json" else ("모멘텀+스크린" if src == "screen" else src)
        lines.append(f"| {pd.get('date')} | {src} | {pd.get('n_picks')} | {note} |")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("*상세 JSON·아주 긴 마크다운(시뮬레이터용)은 `--detail-md` 로 따로 뽑을 수 있습니다.*")
    lines.append("")
    return "\n".join(lines)


def _atomic_write_utf8_sig(path: Path, text: str) -> Path:
    """utf-8-sig + Windows 잠금 시 재시도·대체 파일명."""
    path.parent.mkdir(parents=True, exist_ok=True)
    enc = "utf-8-sig"
    tmp = path.with_name(f".{path.stem}.writing.{os.getpid()}.tmp.md")
    tmp.write_text(text, encoding=enc)
    try:
        for delay in (0, 0.35, 0.7, 1.1, 1.6, 2.2):
            if delay:
                time.sleep(delay)
            try:
                os.replace(tmp, path)
                return path
            except PermissionError:
                continue
        alt = path.with_name(f"{path.stem}_{datetime.now():%Y%m%d_%H%M%S}{path.suffix}")
        try:
            os.replace(tmp, alt)
        except PermissionError:
            alt.write_text(text, encoding=enc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        logger.warning(
            "워크포워드 파일을 기본 경로에 쓸 수 없어 대체 경로에 저장했습니다: %s",
            alt,
        )
        return alt
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_brief_walkforward_report(payload: dict, path: Path) -> Path:
    """사람용 짧은 요약 .md (utf-8-sig)."""
    return _atomic_write_utf8_sig(path, render_walkforward_brief_report(payload))


def write_markdown_report(payload: dict, path: Path) -> Path:
    """시뮬레이터용 상세 마크다운 (utf-8-sig)."""
    return _atomic_write_utf8_sig(path, render_walkforward_markdown(payload))
