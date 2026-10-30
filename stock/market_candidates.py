"""전 시장을 같은 기준으로 계산한 뒤 상세 검사 후보를 최대 160개로 줄인다."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

import pandas as pd

from stock import kiwoom_api as kw
from stock.krx_market import MarketDataError, get_adjusted_history, get_history, get_universe
from stock.overnight_technical import analyze_overnight_setup

MAX_CANDIDATES = 160
_KST = ZoneInfo("Asia/Seoul")
_DATA_ISSUES = {
    "execution_strength_unavailable": "체결강도 미수신",
    "snapshot_missing": "당일 시세 미수신",
    "snapshot_date_mismatch": "시세 날짜 불일치",
    "snapshot_time_missing": "체결 시각 미수신 또는 형식 오류",
    "snapshot_from_future": "시세 시각 불일치",
    "snapshot_fields_missing": "시세 필수 항목 미수신",
    "snapshot_numbers_invalid": "시세 숫자 오류",
    "history_missing": "과거 차트 미수신",
    "history_date_missing": "차트 기준일 자료 미수신",
    "history_dates_invalid": "차트 날짜 오류",
    "history_fields_missing": "차트 필수 항목 미수신",
    "history_numbers_invalid": "차트 숫자 오류",
    "history_price_basis_mismatch": "차트와 시세의 가격 기준 불일치",
    "history_market_scope_mismatch": "차트와 시세의 거래시장 범위 불일치",
    "invalid_price_range": "시가·고가·저가·현재가 관계 오류",
    "previous_price_missing": "이전 거래일 가격 미수신",
    "adjusted_history_missing": "공식 보정 차트 미수신",
    "adjusted_history_invalid": "공식 보정 차트 검증 실패",
}


def candidate_rank(item: dict) -> tuple:
    # 새 가중치 없이 기존 기술점수로 비교한다. 동점이면 거래대금·코드 순서.
    return (-float(item.get("candidate_pre_score") or 0),
            -float(item.get("trading_value") or 0), str(item.get("stock_code") or ""))


def _candidate(code: str, info: dict, history: pd.DataFrame, as_of: date, snapshot: dict | None) -> tuple[dict | None, str]:
    columns = ("Open", "High", "Low", "Close", "Volume", "Value")
    if not isinstance(history.index, pd.DatetimeIndex) or history.index.hasnans or history.index.has_duplicates:
        return None, "history_dates_invalid"
    if not set(columns) <= set(history.columns):
        return None, "history_fields_missing"
    frame = history.loc[history.index.date <= as_of].copy()
    frame = frame.loc[:, columns].sort_index().apply(pd.to_numeric, errors="coerce")
    price_source = history.attrs.get("source", "KRX regular-session daily bar")
    timestamp = None
    if snapshot is not None:
        if history.attrs.get("market_scope") and history.attrs["market_scope"] != snapshot.get("market_scope"):
            return None, "history_market_scope_mismatch"
        if snapshot.get("date") != as_of.strftime("%Y%m%d"):
            return None, "snapshot_date_mismatch"
        try:
            stamp = datetime.strptime(snapshot["date"] + str(snapshot.get("time") or ""), "%Y%m%d%H%M%S").replace(tzinfo=_KST)
        except ValueError:
            return None, "snapshot_time_missing"
        if stamp > datetime.now(_KST):
            return None, "snapshot_from_future"
        strength = kw.parse_execution_strength(snapshot.get("execution_strength"))
        if strength is None:
            return None, "execution_strength_unavailable"
        values = [snapshot.get(key) for key in columns]
        if any(value is None for value in values):
            return None, "snapshot_fields_missing"
        try:
            values = [float(value) for value in values]
            base_price = float(snapshot.get("base_price") or 0)
        except (ValueError, TypeError, OverflowError):
            return None, "snapshot_numbers_invalid"
        if not all(isfinite(value) for value in (*values, base_price)):
            return None, "snapshot_numbers_invalid"
        verified_adjustment = (history.attrs.get("adjusted") is True
                               and history.attrs.get("adjustment_as_of") == as_of.isoformat()
                               and history.attrs.get("source") == "kiwoom_ka10081_AL")
        if not verified_adjustment and not frame.empty and frame.index[-1].date() < as_of:
            if base_price <= 0 or float(frame.iloc[-1]["Close"]) != base_price:
                return None, "history_price_basis_mismatch"
        frame.loc[pd.Timestamp(as_of)] = values
        price_source, timestamp = snapshot["source"], stamp.isoformat()
    if frame.empty or frame.index[-1].date() != as_of:
        return None, "history_date_missing"
    if len(frame) < 35:  # 현재 기술엔진의 MACD 계산에 필요한 최소 길이
        return None, "indicator_history_insufficient"
    if frame.isna().any().any():
        return None, "history_fields_missing"
    if frame.isin([float("inf"), -float("inf")]).any().any() or (frame < 0).any().any():
        return None, "history_numbers_invalid"
    last = frame.iloc[-1]
    if min(last["Open"], last["High"], last["Low"], last["Close"]) <= 0 or last["Volume"] <= 0:
        return None, "no_trades_or_price"
    if not last["Low"] <= min(last["Open"], last["Close"]) <= max(last["Open"], last["Close"]) <= last["High"]:
        return None, "invalid_price_range"
    previous = float(frame.iloc[-2]["Close"])
    if previous <= 0:
        return None, "previous_price_missing"
    technical = analyze_overnight_setup(frame, current_price=float(last["Close"]))
    score = float(technical.get("score") or 0)
    avg_volume = frame["Volume"].iloc[-21:-1].mean()
    ratio = float(last["Volume"] / avg_volume) if avg_volume > 0 else None
    change = (last["Close"] / previous - 1) * 100
    previous_change = (previous / float(frame.iloc[-3]["Close"]) - 1) * 100 if frame.iloc[-3]["Close"] > 0 else 0
    ma5, ma20 = frame["Close"].tail(5).mean(), frame["Close"].tail(20).mean()
    high20 = float(frame["High"].tail(20).max())
    near_high = (high20 - last["Close"]) / high20 * 100 if high20 > 0 else None
    sources = []
    price_range = float(last["High"] - last["Low"])
    close_position = (float(last["Close"] - last["Low"]) / price_range * 100) if price_range > 0 else 50
    if 2 <= change <= 10 and last["Value"] >= 50_000_000_000 and ratio is not None and ratio >= 1 and near_high is not None and (near_high <= 3 or close_position >= 65):
        sources.append("leader")
    if -3.5 <= change <= 2.5 and last["Close"] >= ma20 * .98 and ma5 >= ma20 * .98 and last["Value"] >= 30_000_000_000 and ratio is not None and ratio >= .5 and near_high is not None and 1 <= near_high <= 12:
        sources.append("pullback")
    if previous_change >= 4 and -4 <= change <= 3 and last["Close"] >= ma20 * .98 and ma5 >= ma20 * .98 and last["Value"] >= 30_000_000_000:
        sources.append("cooldown")
    if -3 <= change <= 9 and last["Value"] >= 100_000_000_000 and ratio is not None and ratio >= .5:
        sources.append("large_value")
    if change >= 2:
        sources.append("momentum")
    # 특정 종류에 해당하지 않아도 유효한 시장 종목은 비교에서 빠뜨리지 않는다.
    return {**info, "stock_code": code, "theme": "", "theme_diff": 0.0, "theme_score": 0.0,
            "theme_rank": 0, "stock_diff": round(float(change), 4),
            "candidate_source": sources[0] if sources else "market",
            "candidate_sources": sources or ["market"], "candidate_source_labels": [],
            "candidate_pre_score": score, "candidate_pre_score_rule": "existing_overnight_technical",
            "trading_value": float(last["Value"]), "volume_ratio20": ratio,
            "candidate_price": float(last["Close"]), "candidate_price_source": price_source,
            "candidate_price_timestamp": timestamp, "candidate_bar_date": as_of.isoformat(),
            "candidate_received_at": snapshot.get("received_at") if snapshot else None,
            "candidate_collection_started_at": snapshot.get("collection_started_at") if snapshot else None,
            "candidate_collection_completed_at": snapshot.get("collection_completed_at") if snapshot else None,
            "candidate_market_scope": snapshot.get("market_scope") if snapshot else history.attrs.get("market_scope", "KRX regular session"),
            "candidate_history_source": history.attrs.get("source", "KRX raw daily bars"),
            "candidate_history_market_scope": history.attrs.get("market_scope"),
            "candidate_adjustment_as_of": history.attrs.get("adjustment_as_of"),
            "execution_strength": strength if snapshot is not None else None,
            "execution_strength_source": "trade_strength" if snapshot is not None else "unavailable",
            "execution_strength_timestamp": timestamp,
            "candidate_history_count": len(frame),
            "_analysis_history": {"dates": frame.index.strftime("%Y-%m-%d").tolist(),
                                  "values": frame.values.tolist(), "attrs": dict(history.attrs)},
            "_candidate_technical": technical}, ""


def collect_market_candidates(as_of: date | None = None) -> tuple[list[dict], dict]:
    """전 시장 명단·공식 보정 이력과 당일 시세를 구분해 모은다."""
    live = as_of is None
    day = as_of or datetime.now(_KST).date()
    _, history_meta = get_history(day - timedelta(days=1) if live else day, bars=2)
    master_day = date.fromisoformat(history_meta["history_end"])
    members, coverage = get_universe(master_day)
    frames, adjustment_meta = get_adjusted_history(day, members, include_as_of=not live)
    excluded = dict(coverage["excluded"])
    missing, snapshots = dict(adjustment_meta["missing"]), {}
    if live:
        # 전일 KRX 명단만 사용하면 당일 새 상장을 놓칠 수 있어 현행 명단도 대조한다.
        current = kw.get_stock_master(refresh=True)
        market_map = {"거래소": "KOSPI", "코스피": "KOSPI", "코스닥": "KOSDAQ",
                      "KOSPI": "KOSPI", "KOSDAQ": "KOSDAQ", "KOSDAQ GLOBAL": "KOSDAQ"}
        present_markets = {market_map.get(str(row.get("market") or "")) for row in current.values()}
        if not {"KOSPI", "KOSDAQ"} <= present_markets:
            raise MarketDataError("키움 현행 명단의 한쪽 시장이 비어 있습니다")
        for code, row in current.items():
            if market_map.get(str(row.get("market") or "")) and code not in members and code not in excluded:
                missing[code] = "new_or_unclassified_listing"
        for code in members:
            if code not in current:
                missing[code] = "absent_from_current_master"
        snapshots = kw.get_market_snapshots(sorted(members))
        for market in ("KOSPI", "KOSDAQ"):
            if not any(code in snapshots for code, info in members.items() if info["market"] == market):
                raise MarketDataError(f"{market} 전체 스냅샷 미수신")
    results = []
    for code, info in sorted(members.items()):
        if code in missing:
            continue
        frame = frames.get(code)
        if frame is None:
            missing[code] = "history_missing"
            continue
        if live and code not in snapshots:
            missing[code] = "snapshot_missing"
            continue
        item, reason = _candidate(code, info, frame, day, snapshots.get(code) if live else None)
        if item is None:
            missing[code] = reason
        else:
            results.append(item)
    summary = {**history_meta, **{key: value for key, value in adjustment_meta.items() if key != "missing"},
               "universe_date": master_day.isoformat(), "evaluation_date": day.isoformat(),
               "listed": coverage["listed"], "listed_by_market": coverage["listed_by_market"],
               "eligible": len(members), "valid": len(results),
               "excluded_counts": dict(Counter(excluded.values())),
               "missing_counts": dict(Counter(missing.values())), "live": live,
               "preselection_rule": "existing_overnight_technical; not backtest-optimized"}
    if snapshots:
        quote = next(iter(snapshots.values()))
        summary.update(collection_started_at=quote.get("collection_started_at"),
                       collection_completed_at=quote.get("collection_completed_at"))
    if live:
        from telegram_bot.sender import record_recommendation_issue
        for code, reason in missing.items():
            if reason in _DATA_ISSUES:
                name = members.get(code, {}).get("name") or code
                record_recommendation_issue("후보 자료", _DATA_ISSUES[reason], target=f"{name}({code})",
                                            handling="해당 종목은 이번 후보에서 제외", code=code)
    # 160개 제한은 이 함수가 아닌 출처 합치기가 끝난 외부 한 곳에서만 적용한다.
    for row in results:
        row["candidate_pool_coverage"] = summary
    if not results:
        raise MarketDataError(f"전 시장의 유효 후보 없음: {summary['missing_counts']}")
    results.sort(key=candidate_rank)
    return results, {**summary, "missing": missing, "excluded": excluded}
