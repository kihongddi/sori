from __future__ import annotations

import json
import os
import time
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from stock.backtest import _get_t1_intraday_window
from stock.data import _norm_stk_cd, get_price_at_kst_hhmm, is_nxt_eligible
from stock.screener import screen_stocks
from stock.strict_intraday import StrictIntradayUnavailable, get_strict_t1_intraday_window
from stock.theme_diversify import theme_diversify_penalty, theme_key
from stock.walkforward_daily_swing import (
    build_momentum_candidates_for_date,
    iter_krx_market_days,
    json_sanitize,
    krx_marcap_universe,
)
from utils.market_calendar import is_market_day

KST = ZoneInfo("Asia/Seoul")
NXT_LAUNCH_DATE = date(2025, 3, 4)

OLD_MAX_RECOMMENDATIONS = 3
OLD_MIN_MAIN = 1
OLD_MAIN_SCORE_THRESHOLD = 39.0
OLD_MAIN_MAX_DAILY_GAIN = 12.0
OLD_MAIN_STRONG_SCORE_THRESHOLD = 52.0
OLD_MAIN_STRONG_MAX_DAILY_GAIN = 15.0
OLD_MAIN_MIN_OVERNIGHT_SCORE = 45.0
OLD_MAIN_FALLBACK_SCORE_THRESHOLD = 48.0
OLD_MAIN_FALLBACK_MAX_DAILY_GAIN = 20.0
OLD_MAIN_FALLBACK_MIN_OVERNIGHT_SCORE = 45.0

NEW_MAX_RECOMMENDATIONS = 3
NEW_MIN_RECOMMEND_SCORE = 52.0
NEW_MAIN_SCORE_THRESHOLD = 66.0
NEW_MAIN_MAX_DAILY_GAIN = 14.0
NEW_MAIN_STRONG_SCORE_THRESHOLD = 74.0
NEW_MAIN_STRONG_MAX_DAILY_GAIN = 18.0
NEW_MAIN_MIN_OVERNIGHT_SCORE = 60.0
NEW_MAIN_MIN_VOLUME_RATIO = 1.0

MIN_TRADING_VALUE = 5_000_000_000
_ENTRY_PROXY_CACHE: dict[tuple[str, str, str], tuple[float, str]] = {}
_WINDOW_CACHE: dict[tuple[str, str, str], dict | None] = {}


def _next_market_day(d: date) -> date:
    cur = d + timedelta(days=1)
    while not is_market_day(datetime.combine(cur, datetime.min.time())):
        cur += timedelta(days=1)
    return cur


def _last_evaluable_rec_date(until: date, today: date | None = None) -> date:
    today = today or datetime.now(KST).date()
    cur = until
    while cur >= date(2000, 1, 1):
        if is_market_day(datetime.combine(cur, datetime.min.time())) and _next_market_day(cur) <= today:
            return cur
        cur -= timedelta(days=1)
    raise ValueError("No evaluable recommendation date found")


def _score(row: dict, field: str) -> float:
    try:
        if field == "legacy_screen_score":
            raw = row.get("legacy_screen_score")
            if raw is None:
                raw = (row.get("score_breakdown") or {}).get("legacy_total")
        elif field == "overnight_edge_score":
            raw = row.get("overnight_edge_score")
            if raw is None:
                raw = (row.get("score_breakdown") or {}).get("overnight_edge", {}).get("total")
        else:
            raw = row.get(field)
        return float(raw or 0.0)
    except Exception:
        return 0.0


def _select_with_theme_diversify_by_score(pool: list[dict], top_n: int, score_field: str) -> list[dict]:
    if top_n <= 0 or not pool:
        return []
    remaining = [dict(x) for x in pool]
    selected: list[dict] = []
    theme_counts: Counter[str] = Counter()

    while remaining and len(selected) < top_n:
        best_i = -1
        best_eff = -1e18
        for i, row in enumerate(remaining):
            prior = theme_counts.get(theme_key(row), 0)
            eff = _score(row, score_field) + theme_diversify_penalty(prior)
            if eff > best_eff:
                best_eff = eff
                best_i = i
        if best_i < 0:
            break
        pick = remaining.pop(best_i)
        prior = theme_counts.get(theme_key(pick), 0)
        penalty = theme_diversify_penalty(prior)
        pick["theme_diversify_penalty"] = penalty
        pick["selection_score"] = round(_score(pick, score_field), 4)
        pick["selection_score_effective"] = round(_score(pick, score_field) + penalty, 4)
        theme_counts[theme_key(pick)] += 1
        selected.append(pick)
    return selected


def _bad_news(row: dict) -> bool:
    joined = " ".join(str(x) for x in (row.get("risk_warnings") or []))
    joined += " " + " ".join(str(x) for x in (row.get("news_issues") or []))
    return any(
        token in joined
        for token in (
            "악재",
            "유상증자",
            "유증",
            "소송",
            "상장폐지",
            "횡령",
            "배임",
            "적자",
            "파산",
        )
    )


def _old_main_decision(row: dict) -> tuple[bool, str, list[str]]:
    score_total = _score(row, "legacy_screen_score")
    stock_gain = float(row.get("stock_diff") or 0.0)
    above_ma5 = bool(row.get("above_ma5", True))
    overnight_verdict = str(row.get("overnight_verdict") or "")
    overnight_score = float(row.get("overnight_score") or 0.0)

    base_ok = (
        score_total >= OLD_MAIN_SCORE_THRESHOLD
        and stock_gain <= OLD_MAIN_MAX_DAILY_GAIN
        and above_ma5
        and overnight_verdict not in ("위험", "보류", "데이터 부족")
    )
    if base_ok:
        return True, "old_basic", ["old basic main"]

    warnings = [str(x) for x in (row.get("risk_warnings") or []) if str(x).strip()]
    trading_value = int(row.get("trading_value") or 0)
    volume_ratio = float(row.get("volume_ratio20") or 0.0)
    inv_foreign = int(row.get("inv_foreign") or 0)
    inv_inst = int(row.get("inv_inst") or 0)

    blockers: list[str] = []
    if bool(row.get("is_sanghan")) or any("상한가 구간" in w for w in warnings):
        blockers.append("상한가 구간")
    if stock_gain >= 20.0:
        blockers.append(f"당일 +{stock_gain:.1f}% 과열")
    if not above_ma5:
        blockers.append("5일선 이탈")
    if trading_value < MIN_TRADING_VALUE:
        blockers.append(f"거래대금 부족 ({trading_value // 100_000_000}억)")
    if volume_ratio < NEW_MAIN_MIN_VOLUME_RATIO:
        blockers.append(f"거래량 부족 ({volume_ratio:.2g}배)")
    if inv_foreign < 0 and inv_inst < 0:
        blockers.append("외인+기관 동시매도")
    if _bad_news(row):
        blockers.append("악재 뉴스")
    if overnight_verdict == "데이터 부족":
        blockers.append("기술 데이터 부족")

    strong_ok = (
        not blockers
        and score_total >= OLD_MAIN_STRONG_SCORE_THRESHOLD
        and stock_gain <= OLD_MAIN_STRONG_MAX_DAILY_GAIN
        and overnight_score >= OLD_MAIN_MIN_OVERNIGHT_SCORE
    )
    if strong_ok:
        return True, "old_strong", [
            f"old score {score_total:.1f}",
            f"day gain {stock_gain:+.1f}%",
            f"overnight {overnight_score:.0f}",
        ]

    notes: list[str] = []
    if score_total < OLD_MAIN_SCORE_THRESHOLD:
        notes.append(f"기존 메인 점수 미달 ({score_total:.1f}점)")
    elif score_total < OLD_MAIN_STRONG_SCORE_THRESHOLD:
        notes.append(f"기존 보완 메인 점수 미달 ({score_total:.1f}점)")
    if stock_gain > OLD_MAIN_STRONG_MAX_DAILY_GAIN:
        notes.append(f"당일 +{stock_gain:.1f}% 급등")
    if overnight_verdict in ("위험", "보류") and overnight_score < OLD_MAIN_MIN_OVERNIGHT_SCORE:
        notes.append(f"기술엔진 점수 부족 ({overnight_score:.0f}점)")
    notes.extend(blockers)
    return False, "old_risk", list(dict.fromkeys(notes))


def _old_fallback_main_decision(row: dict) -> tuple[bool, list[str]]:
    score_total = _score(row, "legacy_screen_score")
    stock_gain = float(row.get("stock_diff") or 0.0)
    overnight_verdict = str(row.get("overnight_verdict") or "")
    overnight_score = float(row.get("overnight_score") or 0.0)
    warnings = [str(x) for x in (row.get("risk_warnings") or []) if str(x).strip()]
    trading_value = int(row.get("trading_value") or 0)

    blockers: list[str] = []
    if bool(row.get("is_sanghan")) or any("상한가 구간" in w for w in warnings):
        blockers.append("상한가 구간")
    if stock_gain >= OLD_MAIN_FALLBACK_MAX_DAILY_GAIN:
        blockers.append(f"당일 +{stock_gain:.1f}% 과열")
    if trading_value < MIN_TRADING_VALUE:
        blockers.append(f"거래대금 부족 ({trading_value // 100_000_000}억)")
    if _bad_news(row):
        blockers.append("악재 뉴스")
    if overnight_verdict == "데이터 부족":
        blockers.append("기술 데이터 부족")
    if score_total < OLD_MAIN_FALLBACK_SCORE_THRESHOLD:
        blockers.append(f"중심 후보 점수 미달 ({score_total:.1f}점)")
    if overnight_score < OLD_MAIN_FALLBACK_MIN_OVERNIGHT_SCORE:
        blockers.append(f"기술엔진 점수 부족 ({overnight_score:.0f}점)")
    if blockers:
        return False, list(dict.fromkeys(blockers))
    return True, [
        "old fallback main",
        f"score {score_total:.1f}",
        f"day gain {stock_gain:+.1f}%",
        f"overnight {overnight_score:.0f}",
    ]


def _new_main_decision(row: dict) -> tuple[bool, str, list[str]]:
    score_total = _score(row, "overnight_edge_score")
    stock_gain = float(row.get("stock_diff") or 0.0)
    above_ma5 = bool(row.get("above_ma5", True))
    overnight_verdict = str(row.get("overnight_verdict") or "")
    overnight_score = float(row.get("overnight_score") or 0.0)

    base_ok = (
        score_total >= NEW_MAIN_SCORE_THRESHOLD
        and stock_gain <= NEW_MAIN_MAX_DAILY_GAIN
        and above_ma5
        and overnight_verdict in ("종가 진입 적합", "조건부 진입", "양호")
        and overnight_score >= NEW_MAIN_MIN_OVERNIGHT_SCORE
    )
    if base_ok:
        return True, "new_basic", ["new basic main"]

    warnings = [str(x) for x in (row.get("risk_warnings") or []) if str(x).strip()]
    trading_value = int(row.get("trading_value") or 0)
    volume_ratio = float(row.get("volume_ratio20") or 0.0)
    inv_foreign = int(row.get("inv_foreign") or 0)
    inv_inst = int(row.get("inv_inst") or 0)

    blockers: list[str] = []
    if bool(row.get("is_sanghan")) or any("상한가 구간" in w for w in warnings):
        blockers.append("상한가 구간")
    if stock_gain >= 20.0:
        blockers.append(f"당일 +{stock_gain:.1f}% 과열")
    if not above_ma5:
        blockers.append("5일선 이탈")
    if trading_value < MIN_TRADING_VALUE:
        blockers.append(f"거래대금 부족 ({trading_value // 100_000_000}억)")
    if volume_ratio < NEW_MAIN_MIN_VOLUME_RATIO:
        blockers.append(f"거래량 부족 ({volume_ratio:.2g}배)")
    if inv_foreign < 0 and inv_inst < 0:
        blockers.append("외인+기관 동시매도")
    if _bad_news(row):
        blockers.append("악재 뉴스")
    if overnight_verdict == "데이터 부족":
        blockers.append("기술 데이터 부족")

    strong_ok = (
        not blockers
        and score_total >= NEW_MAIN_STRONG_SCORE_THRESHOLD
        and stock_gain <= NEW_MAIN_STRONG_MAX_DAILY_GAIN
        and overnight_score >= NEW_MAIN_MIN_OVERNIGHT_SCORE
    )
    if strong_ok:
        return True, "new_strong", [
            f"new score {score_total:.1f}",
            f"day gain {stock_gain:+.1f}%",
            f"overnight {overnight_score:.0f}",
        ]

    notes: list[str] = []
    if score_total < NEW_MAIN_SCORE_THRESHOLD:
        notes.append(f"종가베팅 메인 점수 미달 ({score_total:.1f}점)")
    elif score_total < NEW_MAIN_STRONG_SCORE_THRESHOLD:
        notes.append(f"보완 메인 점수 미달 ({score_total:.1f}점)")
    if stock_gain > NEW_MAIN_STRONG_MAX_DAILY_GAIN:
        notes.append(f"당일 +{stock_gain:.1f}% 급등")
    if overnight_verdict in ("위험", "보류") and overnight_score < NEW_MAIN_MIN_OVERNIGHT_SCORE:
        notes.append(f"기술엔진 점수 부족 ({overnight_score:.0f}점)")
    notes.extend(blockers)
    return False, "new_risk", list(dict.fromkeys(notes))


def select_legacy_engine(rows: list[dict]) -> list[dict]:
    main_pool: list[dict] = []
    risk_pool: list[dict] = []
    for row in rows:
        item = dict(row)
        ok, reason, notes = _old_main_decision(item)
        item["engine_bucket"] = "main" if ok else "risk"
        item["engine_reason"] = reason
        item["engine_notes"] = notes
        if ok:
            main_pool.append(item)
        else:
            risk_pool.append(item)

    main_pool.sort(key=lambda x: _score(x, "legacy_screen_score"), reverse=True)
    risk_pool.sort(key=lambda x: _score(x, "legacy_screen_score"), reverse=True)

    selected = _select_with_theme_diversify_by_score(
        main_pool,
        min(OLD_MIN_MAIN, OLD_MAX_RECOMMENDATIONS) if main_pool else 0,
        "legacy_screen_score",
    )
    remaining = max(0, OLD_MAX_RECOMMENDATIONS - len(selected))
    selected += _select_with_theme_diversify_by_score(risk_pool, remaining, "legacy_screen_score")

    if len(selected) < OLD_MAX_RECOMMENDATIONS:
        used = {(_norm_stk_cd(x.get("stock_code")), str(x.get("name") or "")) for x in selected}
        fill_pool = [
            x
            for x in (main_pool + risk_pool)
            if (_norm_stk_cd(x.get("stock_code")), str(x.get("name") or "")) not in used
        ]
        fill_pool.sort(key=lambda x: _score(x, "legacy_screen_score"), reverse=True)
        selected += _select_with_theme_diversify_by_score(
            fill_pool,
            OLD_MAX_RECOMMENDATIONS - len(selected),
            "legacy_screen_score",
        )

    if not any(x.get("engine_bucket") == "main" for x in selected) and risk_pool:
        for candidate in sorted(risk_pool, key=lambda x: _score(x, "legacy_screen_score"), reverse=True):
            can_promote, notes = _old_fallback_main_decision(candidate)
            if not can_promote:
                continue
            key = (_norm_stk_cd(candidate.get("stock_code")), str(candidate.get("name") or ""))
            selected = [
                x
                for x in selected
                if (_norm_stk_cd(x.get("stock_code")), str(x.get("name") or "")) != key
            ][: OLD_MAX_RECOMMENDATIONS - 1]
            promoted = dict(candidate)
            promoted["engine_bucket"] = "main"
            promoted["engine_reason"] = "old_fallback_best"
            promoted["engine_notes"] = notes
            promoted["selection_score"] = round(_score(promoted, "legacy_screen_score"), 4)
            selected.insert(0, promoted)
            break

    out = []
    for item in selected[:OLD_MAX_RECOMMENDATIONS]:
        row = dict(item)
        row["engine"] = "legacy"
        row["engine_label"] = "기존 엔진"
        row["selection_score_type"] = "legacy_screen_score"
        row["selection_score"] = round(_score(row, "legacy_screen_score"), 4)
        out.append(row)
    return out


def select_new_engine(rows: list[dict]) -> list[dict]:
    main_pool: list[dict] = []
    risk_pool: list[dict] = []
    for row in rows:
        score_total = _score(row, "overnight_edge_score")
        if score_total < NEW_MIN_RECOMMEND_SCORE:
            continue
        item = dict(row)
        ok, reason, notes = _new_main_decision(item)
        item["engine_bucket"] = "main" if ok else "risk"
        item["engine_reason"] = reason
        item["engine_notes"] = notes
        if ok:
            main_pool.append(item)
        else:
            risk_pool.append(item)

    main_pool.sort(key=lambda x: _score(x, "overnight_edge_score"), reverse=True)
    risk_pool.sort(key=lambda x: _score(x, "overnight_edge_score"), reverse=True)

    selected = _select_with_theme_diversify_by_score(
        main_pool,
        min(1, NEW_MAX_RECOMMENDATIONS) if main_pool else 0,
        "overnight_edge_score",
    )
    remaining = max(0, NEW_MAX_RECOMMENDATIONS - len(selected))
    selected += _select_with_theme_diversify_by_score(risk_pool, remaining, "overnight_edge_score")

    if len(selected) < NEW_MAX_RECOMMENDATIONS:
        used = {(_norm_stk_cd(x.get("stock_code")), str(x.get("name") or "")) for x in selected}
        fill_pool = [
            x
            for x in (main_pool + risk_pool)
            if (_norm_stk_cd(x.get("stock_code")), str(x.get("name") or "")) not in used
        ]
        fill_pool.sort(key=lambda x: _score(x, "overnight_edge_score"), reverse=True)
        selected += _select_with_theme_diversify_by_score(
            fill_pool,
            NEW_MAX_RECOMMENDATIONS - len(selected),
            "overnight_edge_score",
        )

    out = []
    for item in selected[:NEW_MAX_RECOMMENDATIONS]:
        row = dict(item)
        row["engine"] = "new"
        row["engine_label"] = "종가베팅 기대값 엔진"
        row["selection_score_type"] = "overnight_edge_score"
        row["selection_score"] = round(_score(row, "overnight_edge_score"), 4)
        out.append(row)
    return out


def _market_tag_for_row(row: dict, rec_date: date) -> str:
    code = _norm_stk_cd(str(row.get("stock_code") or ""))
    if rec_date < NXT_LAUNCH_DATE:
        return "[KRX]"
    hours = row.get("trading_hours") if isinstance(row.get("trading_hours"), dict) else {}
    if bool(hours.get("nxt")):
        return "[NXT]"
    try:
        if code and is_nxt_eligible(code):
            return "[NXT]"
    except Exception:
        pass
    return "[KRX]"


def _entry_proxy(row: dict, rec_date: date, market_tag: str) -> tuple[float, str]:
    code = _norm_stk_cd(str(row.get("stock_code") or ""))
    cache_key = (code, rec_date.isoformat(), market_tag)
    if cache_key in _ENTRY_PROXY_CACHE:
        return _ENTRY_PROXY_CACHE[cache_key]
    fallback = float(row.get("current_price") or row.get("close_price") or row.get("entry_price") or 0.0)
    if market_tag == "[NXT]":
        target = datetime.combine(rec_date, dt_time(20, 0), tzinfo=KST)
        try:
            price = get_price_at_kst_hhmm(code, target)
            if price and price > 0:
                out = (float(price), "nxt_19:55~20:00_latest_minute")
                _ENTRY_PROXY_CACHE[cache_key] = out
                return out
        except Exception:
            pass
        out = (fallback, "nxt_proxy_missing_close_fallback")
        _ENTRY_PROXY_CACHE[cache_key] = out
        return out
    out = (fallback, "krx_close_proxy")
    _ENTRY_PROXY_CACHE[cache_key] = out
    return out


def _strict_window_fallback_for_krx(code: str, eval_date: date) -> dict | None:
    try:
        window = get_strict_t1_intraday_window(code, eval_date)
    except (StrictIntradayUnavailable, Exception):
        return None
    return {
        "start_price": window["start_price"],
        "window_high": window["window_high"],
        "window_low": window["window_low"],
        "window_close": window["window_close"],
        "sell_window_high": window["sell_window_high"],
        "window_volume": window.get("window_volume", 0),
        "sell_window_volume": window.get("window_volume", 0),
        "sell_high_hh": window.get("sell_high_hh", 9),
        "sell_high_mm": window.get("sell_high_mm", 0),
        "high_hh": window.get("high_hh", 9),
        "high_mm": window.get("high_mm", 0),
        "low_hh": window.get("low_hh", 9),
        "low_mm": window.get("low_mm", 0),
        "source_note": window.get("source_note", "strict_intraday"),
        "eval_window": "09:00~09:10",
    }


def evaluate_pick(row: dict, rec_date: date) -> dict:
    code = _norm_stk_cd(str(row.get("stock_code") or ""))
    eval_date = _next_market_day(rec_date)
    market_tag = _market_tag_for_row(row, rec_date)
    entry, entry_source = _entry_proxy(row, rec_date, market_tag)
    base = {
        "engine": row.get("engine"),
        "engine_label": row.get("engine_label"),
        "rec_date": rec_date.isoformat(),
        "eval_date": eval_date.isoformat(),
        "stock_code": code,
        "stock_name": str(row.get("name") or code),
        "theme": str(row.get("theme") or ""),
        "market_tag": market_tag,
        "engine_bucket": row.get("engine_bucket"),
        "selection_score": row.get("selection_score"),
        "legacy_screen_score": round(_score(row, "legacy_screen_score"), 4),
        "overnight_edge_score": round(_score(row, "overnight_edge_score"), 4),
        "overnight_score": float(row.get("overnight_score") or 0.0),
        "stock_diff": float(row.get("stock_diff") or 0.0),
        "entry_price": entry,
        "entry_source": entry_source,
        "source_pick": json_sanitize(
            {
                "risk_warnings": row.get("risk_warnings") or [],
                "engine_reason": row.get("engine_reason"),
                "engine_notes": row.get("engine_notes") or [],
                "trading_hours": row.get("trading_hours") or {},
            }
        ),
    }
    if not code or entry <= 0:
        base.update({"status": "unavailable", "reason": "no_code_or_entry"})
        return base

    if market_tag == "[NXT]":
        window_key = (code, eval_date.isoformat(), market_tag)
        if window_key in _WINDOW_CACHE:
            window = _WINDOW_CACHE[window_key]
        else:
            window = _get_t1_intraday_window(code, eval_date, market_tag=market_tag)
            _WINDOW_CACHE[window_key] = window
    else:
        window_key = (code, eval_date.isoformat(), market_tag)
        if window_key in _WINDOW_CACHE:
            window = _WINDOW_CACHE[window_key]
        else:
            window = _strict_window_fallback_for_krx(code, eval_date)
            if not window:
                window = _get_t1_intraday_window(code, eval_date, market_tag=market_tag)
            _WINDOW_CACHE[window_key] = window
    if not window:
        base.update(
            {
                "status": "unavailable",
                "reason": f"{market_tag} intraday sell window unavailable",
                "eval_window": "08:00~08:10" if market_tag == "[NXT]" else "09:00~09:10",
            }
        )
        return base

    sell_price = float(window.get("sell_window_high") or 0.0)
    window_high = float(window.get("window_high") or sell_price)
    window_low = float(window.get("window_low") or sell_price)
    if sell_price <= 0:
        base.update({"status": "unavailable", "reason": "bad_sell_window_price"})
        return base

    return_pct = round((sell_price - entry) / entry * 100.0, 4)
    max_pct = round((window_high - entry) / entry * 100.0, 4)
    min_pct = round((window_low - entry) / entry * 100.0, 4)
    base.update(
        {
            "status": "evaluated",
            "eval_window": window.get("eval_window") or ("08:00~08:10" if market_tag == "[NXT]" else "09:00~09:10"),
            "sell_price": sell_price,
            "sell_hhmm": f"{int(window.get('sell_high_hh') or 0):02d}:{int(window.get('sell_high_mm') or 0):02d}",
            "window_high": window_high,
            "window_low": window_low,
            "window_volume": float(window.get("window_volume") or 0.0),
            "sell_window_volume": float(window.get("sell_window_volume") or 0.0),
            "return_pct": return_pct,
            "max_pct": max_pct,
            "min_pct": min_pct,
            "outcome": "승" if return_pct > 0 else "패",
            "hit_3pct": max_pct >= 3.0,
            "hit_5pct": max_pct >= 5.0,
            "touch_minus_5pct": min_pct <= -5.0,
            "source_note": window.get("source_note") or "",
        }
    )
    return base


def _engine_stats(rows: list[dict]) -> dict:
    evaluated = [r for r in rows if r.get("status") == "evaluated"]
    unavailable = [r for r in rows if r.get("status") != "evaluated"]
    if not evaluated:
        return {
            "pick_count": len(rows),
            "evaluated_count": 0,
            "unavailable_count": len(unavailable),
            "win_count": 0,
            "loss_count": 0,
            "win_rate_pct": 0.0,
            "avg_return_pct": 0.0,
            "median_return_pct": 0.0,
            "cumulative_simple_return_pct": 0.0,
            "hit_3pct_rate_pct": 0.0,
            "hit_5pct_rate_pct": 0.0,
            "touch_minus_5pct_rate_pct": 0.0,
            "avg_max_pct": 0.0,
            "avg_min_pct": 0.0,
            "nxt_count": 0,
            "krx_count": 0,
            "entry_fallback_count": 0,
        }
    returns = sorted(float(r.get("return_pct") or 0.0) for r in evaluated)
    mid = len(returns) // 2
    median = returns[mid] if len(returns) % 2 else (returns[mid - 1] + returns[mid]) / 2.0
    wins = sum(1 for r in evaluated if r.get("outcome") == "승")
    n = len(evaluated)
    return {
        "pick_count": len(rows),
        "evaluated_count": n,
        "unavailable_count": len(unavailable),
        "win_count": wins,
        "loss_count": n - wins,
        "win_rate_pct": round(wins / n * 100.0, 2),
        "avg_return_pct": round(sum(returns) / n, 4),
        "median_return_pct": round(median, 4),
        "cumulative_simple_return_pct": round(sum(returns), 4),
        "hit_3pct_rate_pct": round(sum(1 for r in evaluated if r.get("hit_3pct")) / n * 100.0, 2),
        "hit_5pct_rate_pct": round(sum(1 for r in evaluated if r.get("hit_5pct")) / n * 100.0, 2),
        "touch_minus_5pct_rate_pct": round(sum(1 for r in evaluated if r.get("touch_minus_5pct")) / n * 100.0, 2),
        "avg_max_pct": round(sum(float(r.get("max_pct") or 0.0) for r in evaluated) / n, 4),
        "avg_min_pct": round(sum(float(r.get("min_pct") or 0.0) for r in evaluated) / n, 4),
        "nxt_count": sum(1 for r in evaluated if r.get("market_tag") == "[NXT]"),
        "krx_count": sum(1 for r in evaluated if r.get("market_tag") == "[KRX]"),
        "entry_fallback_count": sum(1 for r in evaluated if "fallback" in str(r.get("entry_source") or "")),
    }


def _group_stats(rows: list[dict], key: str) -> dict:
    out: dict[str, dict] = {}
    for row in rows:
        out.setdefault(str(row.get(key) or "-"), []).append(row)
    return {k: _engine_stats(v) for k, v in sorted(out.items())}


def _load_checkpoint(path: Path) -> tuple[list[dict], list[dict], set[str]]:
    if not path.exists():
        return [], [], set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return [], [], set()
    per_day = list(data.get("per_day") or [])
    rows = list(data.get("rows") or [])
    done = {str(x.get("date")) for x in per_day if x.get("date")}
    return per_day, rows, done


def _write_checkpoint(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(json_sanitize(payload), ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def run_overnight_engine_compare(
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
    started = time.time()
    effective_until = _last_evaluable_rec_date(until, today=today)
    checkpoint_path = Path(checkpoint_path) if checkpoint_path else None
    per_day: list[dict] = []
    rows: list[dict] = []
    completed_dates: set[str] = set()
    if checkpoint_path:
        per_day, rows, completed_dates = _load_checkpoint(checkpoint_path)
        if completed_dates and progress_callback:
            progress_callback(f"resume checkpoint: {len(completed_dates)} days, {len(rows)} evaluated picks")

    prev_ohlcv_source = os.environ.get("SORI_WALKFORWARD_OHLCV")
    prev_ttl = os.environ.get("SORI_OHLCV_CACHE_TTL_SEC")
    try:
        os.environ["SORI_WALKFORWARD_OHLCV"] = "pykrx"
        os.environ["SORI_OHLCV_CACHE_TTL_SEC"] = "86400"
        universe = krx_marcap_universe(universe_size)
        market_days = list(iter_krx_market_days(since, effective_until))
        for idx, rec_date in enumerate(market_days, 1):
            if rec_date.isoformat() in completed_dates:
                continue
            eval_date = _next_market_day(rec_date)
            if progress_callback:
                progress_callback(f"[{idx}/{len(market_days)}] {rec_date.isoformat()} -> {eval_date.isoformat()}")

            raw_candidates, mom_diag = build_momentum_candidates_for_date(
                rec_date,
                universe,
                min_change_pct=2.0,
                max_candidates=max_candidates,
                max_scan=max_scan,
                diagnostics=True,
            )
            day_rows: list[dict] = []
            if raw_candidates:
                try:
                    from stock import data as stock_data
                    saved_toss_first = getattr(stock_data, "_TOSS_FIRST", False)
                    stock_data._TOSS_FIRST = False
                except Exception:
                    stock_data = None
                    saved_toss_first = None
                try:
                    buckets = screen_stocks(
                        deepcopy(raw_candidates),
                        main_top_n=9999,
                        high_risk_top_n=9999,
                        ultra_high_risk_top_n=9999,
                        as_of=rec_date,
                        use_adaptive_weights=False,
                        bucket_mode="legacy",
                    )
                finally:
                    if stock_data is not None:
                        stock_data._TOSS_FIRST = saved_toss_first
                pool = (
                    list(buckets.get("main") or [])
                    + list(buckets.get("high_risk") or [])
                    + list(buckets.get("ultra_high_risk") or [])
                )
                old_selected = select_legacy_engine(pool)
                new_selected = select_new_engine(pool)
                for pick in old_selected + new_selected:
                    day_rows.append(evaluate_pick(pick, rec_date))
                rows.extend(day_rows)
                day_meta = {
                    "date": rec_date.isoformat(),
                    "eval_date": eval_date.isoformat(),
                    "raw_candidate_count": len(raw_candidates),
                    "pool_count": len(pool),
                    "legacy_selected": len(old_selected),
                    "new_selected": len(new_selected),
                    "evaluated_rows": sum(1 for r in day_rows if r.get("status") == "evaluated"),
                    "unavailable_rows": sum(1 for r in day_rows if r.get("status") != "evaluated"),
                    "bucket_counts": {
                        "main": len(buckets.get("main") or []),
                        "high_risk": len(buckets.get("high_risk") or []),
                        "ultra_high_risk": len(buckets.get("ultra_high_risk") or []),
                    },
                    "momentum_summary": {
                        "min_change_pct": 2.0,
                        "max_scan": max_scan,
                        "max_candidates": max_candidates,
                    },
                }
            else:
                day_meta = {
                    "date": rec_date.isoformat(),
                    "eval_date": eval_date.isoformat(),
                    "raw_candidate_count": 0,
                    "pool_count": 0,
                    "legacy_selected": 0,
                    "new_selected": 0,
                    "evaluated_rows": 0,
                    "unavailable_rows": 0,
                    "note": "no momentum candidates",
                    "momentum_diagnostics": json_sanitize(mom_diag),
                }
            per_day.append(day_meta)
            if checkpoint_path:
                _write_checkpoint(
                    checkpoint_path,
                    {
                        "since": since.isoformat(),
                        "until": effective_until.isoformat(),
                        "updated_at": datetime.now().isoformat(timespec="seconds"),
                        "per_day": per_day,
                        "rows": rows,
                    },
                )
            if progress_callback:
                progress_callback(
                    f"[{idx}/{len(market_days)}] done rows={len(day_rows)} total={len(rows)}"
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

    legacy_rows = [r for r in rows if r.get("engine") == "legacy"]
    new_rows = [r for r in rows if r.get("engine") == "new"]
    payload = {
        "format_version": "overnight_engine_compare_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "runtime_sec": round(time.time() - started, 2),
        "since": since.isoformat(),
        "requested_until": until.isoformat(),
        "until": effective_until.isoformat(),
        "data_rules": {
            "candidate_rule": "Daily momentum candidates from the same universe; both engines select from the same enriched pool.",
            "entry_proxy": "NXT uses latest 1m price up to 20:00 when available, otherwise close fallback is flagged. KRX uses close proxy.",
            "exit_proxy": "NXT evaluates 08:00~08:10 sell-window high with Toss/Kiwoom minute data. KRX evaluates 09:00~09:10 sell-window high with strict intraday data first. Missing intraday windows stay unavailable.",
            "nxt_launch_date": NXT_LAUNCH_DATE.isoformat(),
        },
        "settings": {
            "universe_size": universe_size,
            "max_scan": max_scan,
            "max_candidates": max_candidates,
        },
        "summary": {
            "legacy": _engine_stats(legacy_rows),
            "new": _engine_stats(new_rows),
            "delta_avg_return_pct": round(
                _engine_stats(new_rows).get("avg_return_pct", 0.0)
                - _engine_stats(legacy_rows).get("avg_return_pct", 0.0),
                4,
            ),
            "delta_win_rate_pct": round(
                _engine_stats(new_rows).get("win_rate_pct", 0.0)
                - _engine_stats(legacy_rows).get("win_rate_pct", 0.0),
                4,
            ),
        },
        "by_market": {
            "legacy": _group_stats(legacy_rows, "market_tag"),
            "new": _group_stats(new_rows, "market_tag"),
        },
        "by_bucket": {
            "legacy": _group_stats(legacy_rows, "engine_bucket"),
            "new": _group_stats(new_rows, "engine_bucket"),
        },
        "per_day": per_day,
        "rows": rows,
    }
    return json_sanitize(payload)


def _fmt_pct(value: Any) -> str:
    try:
        return f"{float(value):+.2f}%"
    except Exception:
        return "0.00%"


def _stats_row(label: str, stats: dict) -> str:
    return (
        f"| {label} | {stats.get('pick_count', 0)} | {stats.get('evaluated_count', 0)} | "
        f"{stats.get('unavailable_count', 0)} | {stats.get('win_count', 0)} / {stats.get('loss_count', 0)} | "
        f"{stats.get('win_rate_pct', 0)}% | {_fmt_pct(stats.get('avg_return_pct', 0))} | "
        f"{_fmt_pct(stats.get('median_return_pct', 0))} | {_fmt_pct(stats.get('cumulative_simple_return_pct', 0))} | "
        f"{stats.get('hit_3pct_rate_pct', 0)}% | {stats.get('touch_minus_5pct_rate_pct', 0)}% |"
    )


def render_overnight_engine_compare_markdown(payload: dict) -> str:
    legacy = (payload.get("summary") or {}).get("legacy") or {}
    new = (payload.get("summary") or {}).get("new") or {}
    delta_avg = (payload.get("summary") or {}).get("delta_avg_return_pct", 0.0)
    delta_wr = (payload.get("summary") or {}).get("delta_win_rate_pct", 0.0)

    lines = [
        "# SORI 종가베팅 엔진 비교 보고서",
        "",
        f"- 기간: **{payload.get('since')} ~ {payload.get('until')}** (요청 종료일: {payload.get('requested_until')})",
        f"- 생성시각: {payload.get('generated_at')}",
        f"- 후보군: 시총 유니버스 {payload.get('settings', {}).get('universe_size')}개 중 "
        f"일별 최대 {payload.get('settings', {}).get('max_scan')}개 스캔, 모멘텀 후보 최대 "
        f"{payload.get('settings', {}).get('max_candidates')}개",
        "- NXT 기준: 2025-03-04 이후 NXT 가능 종목은 08:00~08:10 매도창으로 평가",
        "",
        "## 결론 요약",
        "",
        f"- 새 엔진 평균 수익률 변화: **{_fmt_pct(delta_avg)}p**",
        f"- 새 엔진 승률 변화: **{_fmt_pct(delta_wr)}p**",
        f"- 새 엔진 미평가/데이터 없음: {new.get('unavailable_count', 0)}건",
        "",
        "## 전체 비교",
        "",
        "| 엔진 | 추천 | 평가 | 데이터 없음 | 승/패 | 승률 | 평균 | 중앙값 | 단순합 | +3%도달 | -5%터치 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        _stats_row("기존 엔진", legacy),
        _stats_row("종가베팅 기대값 엔진", new),
        "",
        "## 시장별",
        "",
    ]
    by_market = payload.get("by_market") or {}
    for engine_key, label in (("legacy", "기존 엔진"), ("new", "종가베팅 기대값 엔진")):
        lines.append(f"### {label}")
        lines.append("")
        lines.append("| 시장 | 추천 | 평가 | 데이터 없음 | 승/패 | 승률 | 평균 | 중앙값 | 단순합 | +3%도달 | -5%터치 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for market, stats in (by_market.get(engine_key) or {}).items():
            lines.append(_stats_row(market, stats))
        lines.append("")

    lines.extend(
        [
            "## 버킷별",
            "",
        ]
    )
    by_bucket = payload.get("by_bucket") or {}
    for engine_key, label in (("legacy", "기존 엔진"), ("new", "종가베팅 기대값 엔진")):
        lines.append(f"### {label}")
        lines.append("")
        lines.append("| 버킷 | 추천 | 평가 | 데이터 없음 | 승/패 | 승률 | 평균 | 중앙값 | 단순합 | +3%도달 | -5%터치 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for bucket, stats in (by_bucket.get(engine_key) or {}).items():
            lines.append(_stats_row(bucket, stats))
        lines.append("")

    lines.extend(
        [
            "## 데이터 규칙",
            "",
        ]
    )
    for key, value in (payload.get("data_rules") or {}).items():
        lines.append(f"- **{key}**: {value}")
    lines.extend(
        [
            "",
            "## 해석 주의",
            "",
            "- 이 보고서는 자동 주문 실행 성적이 아니라, 같은 과거 후보군에서 두 엔진이 고른 종목의 다음 거래일 초반 매도창 성적 비교입니다.",
            "- NXT 19:55~20:00 매수가를 못 찾은 경우는 종가 fallback으로 평가하되, `entry_fallback_count`에 따로 남깁니다.",
            "- 분봉 매도창이 없으면 일봉 고가로 대체하지 않고 데이터 없음으로 남깁니다.",
            "- 2025-03-04 이전은 NXT 출범 전이므로 KRX 평가창만 사용합니다.",
            "",
        ]
    )
    return "\n".join(lines)


def write_overnight_engine_compare_reports(payload: dict, output_dir: Path | None = None) -> tuple[Path, Path]:
    output_dir = output_dir or (Path(__file__).resolve().parent.parent / "data")
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"overnight_engine_compare_{payload.get('since')}_{payload.get('until')}"
    json_path = output_dir / f"{stem}.json"
    md_path = output_dir / f"{stem}.md"
    json_path.write_text(json.dumps(json_sanitize(payload), ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    md_path.write_text(render_overnight_engine_compare_markdown(payload), encoding="utf-8-sig", newline="\n")
    return json_path, md_path
