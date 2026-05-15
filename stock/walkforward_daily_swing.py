# stock/walkforward_daily_swing.py
# 매 거래일 '15시 추천 한 번'을 가정한 워크포워드: JSON(있으면) → 없으면 일봉 모멘텀 후보 + screen_stocks(as_of).

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd

from stock.backtest import _eval_t1_prices_for_rec, _next_weekday, _result_outcome
from stock.data import _norm_stk_cd, get_ohlcv_as_of
from stock.screener import screen_stocks
from news.scheduler_state import load_daily_recommendations
from utils.market_calendar import is_market_day

logger = logging.getLogger("sori.stock.walkforward_daily_swing")


def iter_krx_market_days(since: date, until: date):
    d = since
    while d <= until:
        if is_market_day(datetime.combine(d, datetime.min.time())):
            yield d
        d += timedelta(days=1)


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
) -> list[dict]:
    """전일 종가 대비 as_of 종가 상승률이 min_change_pct 이상인 종목(스캔 상한 있음)."""
    out: list[dict] = []
    for code in universe[:max_scan]:
        df = get_ohlcv_as_of(code, as_of, lookback=80)
        if df is None or len(df) < 2:
            continue
        ts = df.index[-1]
        last_d = pd.Timestamp(ts).date()
        if last_d != as_of:
            continue
        prev_close = float(df.iloc[-2]["Close"])
        last = df.iloc[-1]
        close_d = float(last["Close"])
        if prev_close <= 0:
            continue
        pch = (close_d - prev_close) / prev_close * 100.0
        if pch < min_change_pct:
            continue
        out.append(
            {
                "stock_code": code,
                "name": str(code),
                "theme": "모멘텀",
                "theme_diff": 3.0,
                "theme_score": 0.0,
                "theme_rank": 0,
                "stock_diff": round(pch, 2),
            }
        )
        if len(out) >= max_candidates:
            break
    out.sort(key=lambda x: x.get("stock_diff", 0), reverse=True)
    return out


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
) -> tuple[list[dict], str]:
    """
    한 거래일 d에 대해 '그날 추천' 후보를 만들고 T+1 채점까지 수행.
    mode: merged | json_only | screen_only
    반환: (행 목록, 소스 태그 json|screen|empty)
    """
    picks: list[dict] = []
    src = "empty"

    if mode in ("merged", "json_only"):
        jp = picks_from_daily_json(json_store, d)
        if jp:
            picks = jp
            src = "json"

    if not picks and mode in ("merged", "screen_only"):
        cand = build_momentum_candidates_for_date(d, universe)
        if cand:
            buckets = screen_stocks(
                cand,
                main_top_n=5,
                high_risk_top_n=3,
                as_of=d,
                use_adaptive_weights=False,
            )
            picks = (buckets.get("main") or [])[:5] + (buckets.get("high_risk") or [])[:3]
            if picks:
                src = "screen"

    if not picks:
        return [], "empty"

    eval_d = _next_weekday(d)
    rows: list[dict] = []
    for item in picks:
        code = _norm_stk_cd(str(item.get("stock_code") or ""))
        if not code:
            continue
        entry = _entry_for_pick(item, d, src)
        if entry <= 0:
            rows.append(
                {
                    "rec_date": d.isoformat(),
                    "stock_code": code,
                    "source": src,
                    "outcome": "스킵",
                    "return_pct": None,
                    "note": "no_entry",
                }
            )
            continue
        rec = SimpleNamespace(
            stock_code=code,
            stock_name=str(item.get("name") or code),
            entry_price=entry,
            rec_date=d.isoformat(),
        )
        ev = _eval_t1_prices_for_rec(rec, eval_d, d.isoformat())
        if not ev:
            rows.append(
                {
                    "rec_date": d.isoformat(),
                    "stock_code": code,
                    "source": src,
                    "outcome": "스킵",
                    "return_pct": None,
                    "note": "t1_eval_none",
                }
            )
            continue
        oc = ev.get("outcome") or _result_outcome(ev.get("t1_return"), ev.get("hit_stop"))
        rows.append(
            {
                "rec_date": d.isoformat(),
                "stock_code": code,
                "stock_name": str(item.get("name") or code),
                "bucket": str(item.get("bucket") or ""),
                "source": src,
                "outcome": oc,
                "return_pct": float(ev.get("t1_return") or 0),
                "hit_stop": int(ev.get("hit_stop") or 0),
            }
        )
    return rows, src


def run_daily_swing_walkforward(
    since: date,
    until: date,
    *,
    mode: str = "merged",
    universe_size: int = 200,
) -> dict[str, Any]:
    json_store = load_daily_recommendations()
    universe = krx_marcap_universe(universe_size)
    all_rows: list[dict] = []
    per_day: list[dict] = []
    for d in iter_krx_market_days(since, until):
        day_rows, tag = simulate_trading_day(d, json_store=json_store, universe=universe, mode=mode)
        per_day.append({"date": d.isoformat(), "source": tag, "n": len(day_rows)})
        all_rows.extend(day_rows)

    judged = [r for r in all_rows if r.get("outcome") in ("승", "패", "청산")]
    total_j = len(judged)
    wins = sum(1 for r in judged if r["outcome"] == "승")
    liq = sum(1 for r in judged if r["outcome"] == "청산")
    losses = total_j - wins - liq
    skips = len(all_rows) - total_j

    return {
        "since": since.isoformat(),
        "until": until.isoformat(),
        "mode": mode,
        "trading_days": len(per_day),
        "picks_total": len(all_rows),
        "judged_total": total_j,
        "wins": wins,
        "losses": losses,
        "liquidations": liq,
        "skips": skips,
        "win_rate_pct": round(wins / total_j * 100, 1) if total_j else 0.0,
        "per_day": per_day,
        "rows": all_rows,
    }


def write_report(payload: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
