from __future__ import annotations

import itertools
import json
import math
import os
import time
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from stock.data import _norm_stk_cd
from stock.screener import screen_stocks
from stock.strict_intraday import StrictIntradayUnavailable, evaluate_t1_strict_intraday
from stock.strategy_score import issues_to_news_texts, score_factors, score_from_factors
from stock.walkforward_daily_swing import (
    _entry_for_pick,
    build_momentum_candidates_for_date,
    iter_krx_market_days,
    json_sanitize,
    krx_marcap_universe,
)
from utils.market_calendar import is_market_day

COMPONENTS = ("news", "flow", "quant", "theme", "risk")
BASELINE_WEIGHTS = {"news": 25.0, "flow": 30.0, "quant": 20.0, "theme": 15.0, "risk": 15.0}


class OptimizerDataError(RuntimeError):
    """Raised when the optimizer cannot build a complete strict-intraday dataset."""


def _next_market_day(d: date) -> date:
    cur = d + timedelta(days=1)
    while not is_market_day(datetime.combine(cur, datetime.min.time())):
        cur += timedelta(days=1)
    return cur


def _last_evaluable_rec_date(until: date, today: date | None = None) -> date:
    today = today or date.today()
    cur = until
    while cur >= date(2000, 1, 1):
        if is_market_day(datetime.combine(cur, datetime.min.time())) and _next_market_day(cur) <= today:
            return cur
        cur -= timedelta(days=1)
    raise ValueError("No evaluable recommendation date found")


def _condition_label(row: dict) -> str:
    bucket = str(row.get("bucket") or "unknown")
    diff = float(row.get("stock_diff") or 0.0)
    if diff >= 20:
        move = "day_gain_20_plus"
    elif diff >= 15:
        move = "day_gain_15_20"
    elif diff >= 7:
        move = "day_gain_7_15"
    elif diff >= 2:
        move = "day_gain_2_7"
    else:
        move = "day_gain_under_2"
    return f"{bucket}/{move}"


def _eval_stats(rows: list[dict]) -> dict:
    if not rows:
        return {
            "trade_count": 0,
            "win_rate_pct": 0.0,
            "avg_return_pct": 0.0,
            "cumulative_simple_return_pct": 0.0,
            "hit_3pct_rate_pct": 0.0,
            "hit_5pct_rate_pct": 0.0,
            "touch_minus_5pct_rate_pct": 0.0,
            "avg_open_return_pct": 0.0,
            "avg_morning_high_pct": 0.0,
            "avg_morning_low_pct": 0.0,
            "avg_sell_quality_gap_pct": 0.0,
            "best_condition": None,
            "worst_condition": None,
        }
    rets = [float(r["return_pct"]) for r in rows]
    wins = sum(1 for r in rows if str(r.get("outcome")) == "승")
    groups: dict[str, list[float]] = {}
    for row in rows:
        groups.setdefault(_condition_label(row), []).append(float(row["return_pct"]))
    ranked = [
        {"condition": k, "count": len(v), "avg_return_pct": round(sum(v) / len(v), 4)}
        for k, v in groups.items()
        if v
    ]
    ranked.sort(key=lambda x: (x["avg_return_pct"], x["count"]), reverse=True)
    return {
        "trade_count": len(rows),
        "win_rate_pct": round(wins / len(rows) * 100.0, 2),
        "avg_return_pct": round(sum(rets) / len(rets), 4),
        "cumulative_simple_return_pct": round(sum(rets), 4),
        "hit_3pct_rate_pct": round(sum(1 for r in rows if r.get("hit_target1")) / len(rows) * 100.0, 2),
        "hit_5pct_rate_pct": round(sum(1 for r in rows if r.get("hit_target2")) / len(rows) * 100.0, 2),
        "touch_minus_5pct_rate_pct": round(sum(1 for r in rows if r.get("hit_stop")) / len(rows) * 100.0, 2),
        "avg_open_return_pct": round(sum(float(r.get("open_return_pct") or 0.0) for r in rows) / len(rows), 4),
        "avg_morning_high_pct": round(sum(float(r.get("max_pct") or 0.0) for r in rows) / len(rows), 4),
        "avg_morning_low_pct": round(sum(float(r.get("min_pct") or 0.0) for r in rows) / len(rows), 4),
        "avg_sell_quality_gap_pct": round(
            sum(float(r.get("max_pct") or 0.0) - float(r.get("return_pct") or 0.0) for r in rows) / len(rows),
            4,
        ),
        "best_condition": ranked[0] if ranked else None,
        "worst_condition": ranked[-1] if ranked else None,
    }


def _candidate_to_row(item: dict, rec_date: date, eval_date: date, source: str) -> dict:
    code = _norm_stk_cd(str(item.get("stock_code") or ""))
    if not code:
        raise OptimizerDataError(f"no stock_code on {rec_date.isoformat()}: {item}")
    entry = _entry_for_pick(item, rec_date, source)
    if entry <= 0:
        raise OptimizerDataError(f"no entry price for {code} on {rec_date.isoformat()}")

    ev = evaluate_t1_strict_intraday(stock_code=code, entry_price=entry, eval_date=eval_date)
    issues = item.get("news_issues") or []
    texts = issues_to_news_texts(issues if isinstance(issues, list) else [str(issues)])
    factors = score_factors(item, texts)
    score_breakdown = item.get("score_breakdown") or {}
    return {
        "rec_date": rec_date.isoformat(),
        "eval_date": eval_date.isoformat(),
        "stock_code": code,
        "stock_name": str(item.get("name") or code),
        "theme": str(item.get("theme") or ""),
        "bucket": str(item.get("bucket") or ""),
        "entry_price": float(entry),
        "stock_diff": float(item.get("stock_diff") or 0.0),
        "screen_score": float(item.get("screen_score") or score_breakdown.get("total") or 0.0),
        "score_breakdown": json_sanitize(score_breakdown),
        "score_factors": json_sanitize(factors),
        "news_issues": json_sanitize(issues),
        "outcome": ev["outcome"],
        "return_pct": float(ev["t1_return"]),
        "open_return_pct": float(ev["t1_open_return"]),
        "max_pct": float(ev["t1_max"]),
        "min_pct": float(ev["t1_min"]),
        "hit_target1": int(ev["hit_t1"]),
        "hit_target2": int(ev["hit_t2"]),
        "hit_stop": int(ev["hit_stop"]),
        "t1_open": float(ev["t1_open"]),
        "t1_high": float(ev["t1_high"]),
        "t1_low": float(ev["t1_low"]),
        "t1_close": float(ev["t1_close"]),
        "t1_marks": float(ev["mark_price"]),
        "t1_marks_hhmm": f"{int(ev['mh']):02d}:{int(ev['mmc']):02d}",
        "t1_source": str(ev.get("source_note") or ""),
        "t1_eval": json_sanitize(ev),
    }


def build_optimizer_dataset(
    since: date,
    until: date,
    *,
    universe_size: int = 200,
    max_scan: int = 140,
    max_candidates: int = 45,
    today: date | None = None,
    checkpoint_path: Path | None = None,
    progress_callback=None,
) -> dict:
    requested_until = until
    effective_until = _last_evaluable_rec_date(until, today=today)
    universe = krx_marcap_universe(universe_size)
    rows: list[dict] = []
    per_day: list[dict] = []

    checkpoint_path = Path(checkpoint_path) if checkpoint_path else None
    completed_dates: set[str] = set()
    if checkpoint_path and checkpoint_path.exists():
        try:
            ck = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            if ck.get("since") == since.isoformat() and ck.get("until") == effective_until.isoformat():
                rows = list(ck.get("rows") or [])
                per_day = list(ck.get("per_day") or [])
                completed_dates = {str(x.get("date")) for x in per_day if x.get("date")}
                if progress_callback:
                    progress_callback(f"resume checkpoint: {len(completed_dates)} days, {len(rows)} rows")
        except Exception:
            rows = []
            per_day = []
            completed_dates = set()

    market_days = list(iter_krx_market_days(since, effective_until))
    for idx, rec_d in enumerate(market_days, 1):
        if rec_d.isoformat() in completed_dates:
            continue
        eval_d = _next_market_day(rec_d)
        if progress_callback:
            progress_callback(f"[{idx}/{len(market_days)}] {rec_d.isoformat()} -> {eval_d.isoformat()} start")
        raw_candidates, mom_diag = build_momentum_candidates_for_date(
            rec_d,
            universe,
            max_scan=max_scan,
            max_candidates=max_candidates,
            diagnostics=True,
        )
        if not raw_candidates:
            per_day.append(
                {
                    "date": rec_d.isoformat(),
                    "eval_date": eval_d.isoformat(),
                    "candidate_count": 0,
                    "evaluated_candidates": 0,
                    "note": "no_candidates_after_sori_generation",
                    "momentum_diagnostics": json_sanitize(mom_diag),
                }
            )
            if progress_callback:
                progress_callback(f"[{idx}/{len(market_days)}] {rec_d.isoformat()} no candidates")
            if checkpoint_path:
                _write_dataset_checkpoint(checkpoint_path, since, effective_until, rows, per_day)
            continue

        buckets = screen_stocks(
            deepcopy(raw_candidates),
            main_top_n=9999,
            high_risk_top_n=9999,
            as_of=rec_d,
            use_adaptive_weights=False,
        )
        pool = list(buckets.get("main") or []) + list(buckets.get("high_risk") or [])
        if not pool:
            per_day.append(
                {
                    "date": rec_d.isoformat(),
                    "eval_date": eval_d.isoformat(),
                    "candidate_count": len(raw_candidates),
                    "evaluated_candidates": 0,
                    "note": "no_main_or_high_risk_after_screener",
                    "bucket_counts": {
                        "main": len(buckets.get("main") or []),
                        "high_risk": len(buckets.get("high_risk") or []),
                        "ultra_high_risk": len(buckets.get("ultra_high_risk") or []),
                    },
                    "momentum_diagnostics": json_sanitize(mom_diag),
                }
            )
            if progress_callback:
                progress_callback(f"[{idx}/{len(market_days)}] {rec_d.isoformat()} no approved pool")
            if checkpoint_path:
                _write_dataset_checkpoint(checkpoint_path, since, effective_until, rows, per_day)
            continue

        before_n = len(rows)
        for item in pool:
            try:
                rows.append(_candidate_to_row(item, rec_d, eval_d, "screen"))
            except StrictIntradayUnavailable as e:
                raise OptimizerDataError(
                    f"Strict intraday required but unavailable on trading day "
                    f"{rec_d.isoformat()} eval {eval_d.isoformat()}: {e}"
                ) from e
        per_day.append(
            {
                "date": rec_d.isoformat(),
                "eval_date": eval_d.isoformat(),
                "candidate_count": len(raw_candidates),
                "evaluated_candidates": len(rows) - before_n,
                "bucket_counts": {
                    "main": len(buckets.get("main") or []),
                    "high_risk": len(buckets.get("high_risk") or []),
                    "ultra_high_risk": len(buckets.get("ultra_high_risk") or []),
                    "filtered_out": len(buckets.get("filtered_out") or []),
                },
                "momentum_diagnostics": json_sanitize(mom_diag),
            }
        )
        if progress_callback:
            progress_callback(
                f"[{idx}/{len(market_days)}] {rec_d.isoformat()} done "
                f"raw={len(raw_candidates)} pool={len(pool)} added={len(rows) - before_n} total_rows={len(rows)}"
            )
        if checkpoint_path:
            _write_dataset_checkpoint(checkpoint_path, since, effective_until, rows, per_day)

    return {
        "since": since.isoformat(),
        "requested_until": requested_until.isoformat(),
        "until": effective_until.isoformat(),
        "universe_size": universe_size,
        "max_scan": max_scan,
        "max_candidates": max_candidates,
        "trading_days": len(per_day),
        "candidate_rows": len(rows),
        "per_day": per_day,
        "rows": rows,
    }


def _write_dataset_checkpoint(path: Path, since: date, until: date, rows: list[dict], per_day: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(
            {
                "since": since.isoformat(),
                "until": until.isoformat(),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
                "rows": json_sanitize(rows),
                "per_day": json_sanitize(per_day),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
        newline="\n",
    )
    os.replace(tmp, path)


def _score_row(row: dict, weights: dict) -> float:
    return score_from_factors(row.get("score_factors") or {}, weights)


def _select_rows_for_weights(rows_by_day: dict[str, list[dict]], weights: dict, *, main_n: int, high_risk_n: int) -> list[dict]:
    selected: list[dict] = []
    for day, day_rows in rows_by_day.items():
        main = [r for r in day_rows if r.get("bucket") == "main"]
        high = [r for r in day_rows if r.get("bucket") == "high_risk"]
        main.sort(key=lambda r: (_score_row(r, weights), r.get("screen_score", 0.0)), reverse=True)
        high.sort(key=lambda r: (_score_row(r, weights), r.get("screen_score", 0.0)), reverse=True)
        for r in main[:main_n] + high[:high_risk_n]:
            picked = dict(r)
            picked["optimized_score"] = round(_score_row(r, weights), 6)
            selected.append(picked)
    return selected


def _select_baseline_rows(rows_by_day: dict[str, list[dict]], *, main_n: int, high_risk_n: int) -> list[dict]:
    selected: list[dict] = []
    for _day, day_rows in rows_by_day.items():
        main = [r for r in day_rows if r.get("bucket") == "main"]
        high = [r for r in day_rows if r.get("bucket") == "high_risk"]
        main.sort(key=lambda r: float(r.get("screen_score") or 0.0), reverse=True)
        high.sort(key=lambda r: float(r.get("screen_score") or 0.0), reverse=True)
        selected.extend(dict(r) for r in main[:main_n] + high[:high_risk_n])
    return selected


def _weight_grid(step: int) -> list[dict]:
    values = list(range(0, 101, int(step)))
    out: list[dict] = []
    for combo in itertools.product(values, repeat=len(COMPONENTS)):
        if not any(combo):
            continue
        out.append({k: float(v) for k, v in zip(COMPONENTS, combo)})
    return out


def _refine_grid(seed_weights: list[dict], *, radius: int, step: int) -> list[dict]:
    seen: set[tuple[int, int, int, int, int]] = set()
    out: list[dict] = []
    offsets = list(range(-int(radius), int(radius) + 1, int(step)))
    for seed in seed_weights:
        bases = [int(round(float(seed.get(k, 0)))) for k in COMPONENTS]
        for combo in itertools.product(offsets, repeat=len(COMPONENTS)):
            vals = [max(0, min(100, b + off)) for b, off in zip(bases, combo)]
            key = tuple(vals)
            if key in seen or not any(vals):
                continue
            seen.add(key)
            out.append({k: float(v) for k, v in zip(COMPONENTS, vals)})
    return out


def _rank_key(result: dict) -> tuple:
    s = result["stats"]
    return (
        float(s.get("avg_return_pct") or 0.0),
        float(s.get("win_rate_pct") or 0.0),
        -float(s.get("touch_minus_5pct_rate_pct") or 0.0),
        float(s.get("cumulative_simple_return_pct") or 0.0),
    )


def evaluate_weight_grid(
    rows: list[dict],
    weights_list: list[dict],
    *,
    main_n: int = 5,
    high_risk_n: int = 3,
) -> list[dict]:
    rows_by_day: dict[str, list[dict]] = {}
    for row in rows:
        rows_by_day.setdefault(str(row["rec_date"]), []).append(row)
    results: list[dict] = []
    for weights in weights_list:
        selected = _select_rows_for_weights(rows_by_day, weights, main_n=main_n, high_risk_n=high_risk_n)
        results.append({"weights": weights, "stats": _eval_stats(selected)})
    results.sort(key=_rank_key, reverse=True)
    return results


def run_score_weight_optimizer(
    since: date,
    until: date,
    *,
    universe_size: int = 200,
    max_scan: int = 140,
    max_candidates: int = 45,
    main_n: int = 5,
    high_risk_n: int = 3,
    coarse_step: int = 20,
    fine_top_n: int = 25,
    fine_radius: int = 20,
    fine_step: int = 5,
    today: date | None = None,
    checkpoint_path: Path | None = None,
    progress_callback=None,
) -> dict:
    started = time.time()
    prev_ohlcv_source = os.environ.get("SORI_WALKFORWARD_OHLCV")
    prev_ttl = os.environ.get("SORI_OHLCV_CACHE_TTL_SEC")
    try:
        # Candidate generation may use daily bars, but final scoring never does.
        # Keep Kiwoom bandwidth for the strict 09:00~10:00 intraday evaluator.
        os.environ["SORI_WALKFORWARD_OHLCV"] = "pykrx"
        os.environ["SORI_OHLCV_CACHE_TTL_SEC"] = "86400"
        dataset = build_optimizer_dataset(
            since,
            until,
            universe_size=universe_size,
            max_scan=max_scan,
            max_candidates=max_candidates,
            today=today,
            checkpoint_path=checkpoint_path,
            progress_callback=progress_callback,
        )
    finally:
        if prev_ohlcv_source is None:
            os.environ.pop("SORI_WALKFORWARD_OHLCV", None)
        else:
            os.environ["SORI_WALKFORWARD_OHLCV"] = prev_ohlcv_source
        if prev_ttl is None:
            os.environ.pop("SORI_OHLCV_CACHE_TTL_SEC", None)
        else:
            os.environ["SORI_OHLCV_CACHE_TTL_SEC"] = prev_ttl
    rows = list(dataset.get("rows") or [])
    if not rows:
        raise OptimizerDataError("No evaluated candidate rows; refusing to create an empty optimizer report")

    rows_by_day: dict[str, list[dict]] = {}
    for row in rows:
        rows_by_day.setdefault(str(row["rec_date"]), []).append(row)

    baseline_rows = _select_baseline_rows(rows_by_day, main_n=main_n, high_risk_n=high_risk_n)
    baseline = {
        "name": "current_sori_screen_score",
        "weights": BASELINE_WEIGHTS,
        "stats": _eval_stats(baseline_rows),
        "selected_rows": json_sanitize(baseline_rows),
    }

    coarse_weights = _weight_grid(coarse_step)
    if BASELINE_WEIGHTS not in coarse_weights:
        coarse_weights.append(dict(BASELINE_WEIGHTS))
    if progress_callback:
        progress_callback(f"dataset complete: {len(rows)} candidate rows; coarse search {len(coarse_weights)} sets")
    coarse_results = evaluate_weight_grid(rows, coarse_weights, main_n=main_n, high_risk_n=high_risk_n)
    fine_seed = [r["weights"] for r in coarse_results[:max(1, fine_top_n)]]
    fine_weights = _refine_grid(fine_seed, radius=fine_radius, step=fine_step)
    if progress_callback:
        progress_callback(f"fine search {len(fine_weights)} sets")
    fine_results = evaluate_weight_grid(rows, fine_weights, main_n=main_n, high_risk_n=high_risk_n)
    combined = coarse_results + fine_results
    combined.sort(key=_rank_key, reverse=True)
    best = combined[0]
    best_rows = _select_rows_for_weights(rows_by_day, best["weights"], main_n=main_n, high_risk_n=high_risk_n)

    payload = {
        "format_version": "score_weight_optimizer_strict_intraday_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "runtime_sec": round(time.time() - started, 2),
        "since": dataset["since"],
        "requested_until": dataset["requested_until"],
        "until": dataset["until"],
        "last_evaluable_rule": "rec_date included only when next market day's 09:00~10:00 window exists on or before run date",
        "strict_data_rule": "No daily OHLCV price fallback. Kiwoom 1m -> Kiwoom 60m -> Naver minute chart. If the stock has a confirmed zero-volume sell window, it is counted as a -5% sell-window failure instead of being skipped.",
        "selection_rule": {
            "mode": "sori_quota",
            "main_n": main_n,
            "high_risk_n": high_risk_n,
            "ultra_high_risk": "excluded like current 15:00 approved list",
        },
        "search": {
            "components": list(COMPONENTS),
            "coarse_step": coarse_step,
            "coarse_count": len(coarse_weights),
            "fine_top_n": fine_top_n,
            "fine_radius": fine_radius,
            "fine_step": fine_step,
            "fine_count": len(fine_weights),
            "total_evaluated_weight_sets": len(combined),
            "objective_order": ["avg_return_pct", "win_rate_pct", "lower_-5pct_touch", "cumulative_simple_return_pct"],
        },
        "dataset_summary": {
            "trading_days": dataset["trading_days"],
            "candidate_rows": dataset["candidate_rows"],
            "universe_size": dataset["universe_size"],
            "max_scan": dataset["max_scan"],
            "max_candidates": dataset["max_candidates"],
            "per_day": dataset["per_day"],
        },
        "baseline": baseline,
        "best": {
            "weights": best["weights"],
            "stats": best["stats"],
            "selected_rows": json_sanitize(best_rows),
        },
        "top_results": json_sanitize(combined[:30]),
        "candidate_rows": json_sanitize(rows),
    }
    text = json.dumps(payload, ensure_ascii=False)
    forbidden_missing_marker = "intraday" + "_missing"
    if "일봉 fallback" in text or "daily fallback" in text or forbidden_missing_marker in text:
        raise OptimizerDataError("Forbidden fallback marker found in optimizer payload")
    return json_sanitize(payload)


def render_optimizer_markdown(payload: dict) -> str:
    baseline = payload.get("baseline") or {}
    best = payload.get("best") or {}
    bstats = baseline.get("stats") or {}
    ostats = best.get("stats") or {}

    def fmt_weights(w: dict) -> str:
        return ", ".join(f"{k} {float(w.get(k, 0)):g}" for k in COMPONENTS)

    def fmt_cond(c: dict | None) -> str:
        if not c:
            return "-"
        return f"{c.get('condition')} / {c.get('count')}건 / 평균 {c.get('avg_return_pct')}%"

    lines = [
        "# SORI 점수판 최적화 결과",
        "",
        f"- 기간: {payload.get('since')} ~ {payload.get('until')} (요청 종료일: {payload.get('requested_until')})",
        "- 채점: 추천일 종가 근처 매수 -> 다음 거래일 09:00~10:00 분봉 고가/저가만 사용",
        "- 금지: 일봉 대체, 분봉 누락 성공 처리, 거래일 성과 누락",
        f"- 후보: 매 거래일 SORI 후보 생성부터 재실행, 후보 {payload.get('dataset_summary', {}).get('candidate_rows', 0)}건 평가",
        "",
        "## 한눈에 비교",
        "",
        "| 기준 | 거래 수 | 승률 | 평균수익률 | 누적 단순수익률 | +3% 도달 | +5% 도달 | -5% 터치 | 09~10 고점 대비 놓친 폭 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        (
            f"| 현재 SORI 점수판 | {bstats.get('trade_count', 0)} | {bstats.get('win_rate_pct', 0)}% | "
            f"{bstats.get('avg_return_pct', 0)}% | {bstats.get('cumulative_simple_return_pct', 0)}% | "
            f"{bstats.get('hit_3pct_rate_pct', 0)}% | {bstats.get('hit_5pct_rate_pct', 0)}% | "
            f"{bstats.get('touch_minus_5pct_rate_pct', 0)}% | {bstats.get('avg_sell_quality_gap_pct', 0)}% |"
        ),
        (
            f"| 최적화 점수판 | {ostats.get('trade_count', 0)} | {ostats.get('win_rate_pct', 0)}% | "
            f"{ostats.get('avg_return_pct', 0)}% | {ostats.get('cumulative_simple_return_pct', 0)}% | "
            f"{ostats.get('hit_3pct_rate_pct', 0)}% | {ostats.get('hit_5pct_rate_pct', 0)}% | "
            f"{ostats.get('touch_minus_5pct_rate_pct', 0)}% | {ostats.get('avg_sell_quality_gap_pct', 0)}% |"
        ),
        "",
        "## 점수 비중",
        "",
        f"- 현재 SORI 기준: {fmt_weights(baseline.get('weights') or {})}",
        f"- 이번 데이터에서 가장 좋았던 기준: {fmt_weights(best.get('weights') or {})}",
        "",
        "## 조건별 힌트",
        "",
        f"- 현재 SORI에서 좋았던 조건: {fmt_cond(bstats.get('best_condition'))}",
        f"- 현재 SORI에서 나빴던 조건: {fmt_cond(bstats.get('worst_condition'))}",
        f"- 최적화 기준에서 좋았던 조건: {fmt_cond(ostats.get('best_condition'))}",
        f"- 최적화 기준에서 나빴던 조건: {fmt_cond(ostats.get('worst_condition'))}",
        "",
        "## 실행 규칙",
        "",
        f"- {payload.get('strict_data_rule')}",
        f"- 탐색한 점수 조합 수: {payload.get('search', {}).get('total_evaluated_weight_sets', 0)}개",
        f"- 결과 생성 시각: {payload.get('generated_at')}",
        "",
    ]
    return "\n".join(lines)


def write_optimizer_reports(payload: dict, output_dir: Path | None = None) -> tuple[Path, Path]:
    output_dir = output_dir or (Path(__file__).resolve().parents[1] / "data")
    output_dir.mkdir(parents=True, exist_ok=True)
    since = str(payload.get("since"))
    requested_until = str(payload.get("requested_until"))
    stem = f"score_weight_optimizer_{since}_{requested_until}"
    json_path = output_dir / f"{stem}.json"
    md_path = output_dir / f"{stem}.md"
    tmp_json = json_path.with_suffix(json_path.suffix + ".tmp")
    tmp_md = md_path.with_suffix(md_path.suffix + ".tmp")
    tmp_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    tmp_md.write_text(render_optimizer_markdown(payload), encoding="utf-8-sig", newline="\n")
    os.replace(tmp_json, json_path)
    os.replace(tmp_md, md_path)
    return json_path, md_path
