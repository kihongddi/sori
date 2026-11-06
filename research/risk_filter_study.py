"""Research-only bar collection, cross-checks and saved-data strategy comparisons."""
from collections import Counter, defaultdict
import argparse
from datetime import datetime, timedelta
import gzip
import hashlib
from itertools import product
import json
import math
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from research.candidate_mix_simulation import helpers, portfolio_risk, block_ci, write_json, choose_policy, WEIGHTS
from stock.market_candidates import candidate_rank
from stock.overnight_technical import analyze_overnight_setup
from stock.v3_scoring import V3_DEFAULT_WEIGHTS
from stock.trade_review import estimated_domestic_net_return_pct

INPUT = ROOT / "data" / "adjusted_market_history.json"
OUTPUT = ROOT / "data" / "risk_filter_study"
h = helpers()
RULES = {
    "baseline": lambda row: False,
    "gain_15": lambda row: row["stock_diff"] >= 15,
    "gain_12": lambda row: row["stock_diff"] >= 12,
    "gain_10_rsi_75": lambda row: row["stock_diff"] >= 10 and row["rsi14"] > 75,
    "wick_4": lambda row: row["upper_wick_pct"] >= 4,
    "gain_10_wick_4": lambda row: row["stock_diff"] >= 10 and row["upper_wick_pct"] >= 4,
    "below_ma5": lambda row: not row["above_ma5"],
    "volume_07": lambda row: row["volume_ratio20"] < .7,
    "combined": lambda row: (
        row["stock_diff"] >= 15 or (row["stock_diff"] >= 10 and row["rsi14"] > 75)
        or row["upper_wick_pct"] >= 4 or not row["above_ma5"] or row["volume_ratio20"] < .7
    ),
}


def emit(phase, **values):
    print(json.dumps({"phase": phase, **values}, ensure_ascii=False), flush=True)


def minute_page(body, code, anchor):
    """Keep validated public candles only; no response headers or authentication."""
    if str(body.get("return_code")) != "0":
        raise ValueError("minute_api_error")
    if body.get("stk_cd") and str(body["stk_cd"]).split("_")[0] != code:
        raise ValueError("minute_code_mismatch")
    items = body.get("stk_min_pole_chart_qry")
    if not isinstance(items, list):
        raise ValueError("minute_list_missing")
    rows = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("minute_item_invalid")
        if all(item.get(key) in (None, "") for key in
               ("cntr_tm", "open_pric", "high_pric", "low_pric", "cur_prc", "trde_qty", "acc_trde_qty")):
            continue
        stamp = str(item.get("cntr_tm") or "")
        parsed = datetime.strptime(stamp, "%Y%m%d%H%M%S")
        if len(stamp) != 14 or parsed.date().isoformat() > anchor:
            raise ValueError("minute_date_invalid")
        prices = [abs(float(item[key])) for key in ("open_pric", "high_pric", "low_pric", "cur_prc")]
        quantities = [float(item[key]) for key in ("trde_qty", "acc_trde_qty")]
        if not all(math.isfinite(v) for v in prices + quantities) or any(v < 0 or v != int(v) for v in quantities):
            raise ValueError("minute_numbers_invalid")
        o, hi, lo, close = prices
        if quantities[0] > 0 and (min(prices) <= 0 or not lo <= min(o, close) <= max(o, close) <= hi):
            raise ValueError("minute_price_range_invalid")
        rows.append([stamp, *prices, *map(int, quantities)])
    if [row[0] for row in rows] != sorted((row[0] for row in rows), reverse=True):
        raise ValueError("minute_order_invalid")
    return rows


def cutoff_bar(rows, day, *, hhmm=1940):
    """Use complete ten-minute bars only; do not estimate missing turnover."""
    target = datetime.strptime(day + f"{hhmm:04d}", "%Y%m%d%H%M")
    chosen = sorted((row for row in rows if row[0][:8] == day and row[5] > 0
                     and datetime.strptime(row[0], "%Y%m%d%H%M%S") + timedelta(minutes=10) <= target),
                    key=lambda row: row[0])
    if not chosen:
        return None
    volume = sum(row[5] for row in chosen)
    if volume != chosen[-1][6]:
        raise ValueError("minute_cumulative_volume_mismatch")
    return {"Open": chosen[0][1], "High": max(row[2] for row in chosen),
            "Low": min(row[3] for row in chosen), "Close": chosen[-1][4], "Volume": volume,
            "last_bar_start": chosen[-1][0], "bar_count": len(chosen)}


def collect_minutes(*, limit=None, codes=None):
    """Resume per-stock, compressed KRX+NXT history; never edits operating data."""
    from stock import kiwoom_api as kw

    raw = INPUT.read_bytes()
    payload = json.loads(raw)
    if payload["version"] != 2 or payload["market_scope"] != "KRX+NXT" or payload["include_as_of"]:
        raise ValueError("unexpected adjusted history basis")
    calendar = sorted({day for item in payload["stocks"].values() for day in item["dates"]})
    if len(calendar) < 36:
        raise ValueError("minute study requires 35 prior bars and a following price")
    start, end = calendar[34], calendar[-1]
    meta = {"format": "kiwoom_10m_AL_v1", "interval_minutes": 10, "market_scope": "KRX+NXT",
            "adjusted": True, "adjustment_as_of": payload["as_of"], "start": start, "end": end,
            "input_sha256": hashlib.sha256(raw).hexdigest()}
    targets = sorted(payload["stocks"] if codes is None else codes)
    if not set(targets) <= payload["stocks"].keys() or any(
        len(code) != 6 or not code.isascii() or not code.isalnum() for code in targets
    ):
        raise ValueError("unknown minute study symbol")
    if limit is not None:
        if limit < 1:
            raise ValueError("minute collection limit must be positive")
        targets = targets[:limit]
    directory = OUTPUT / "minutes"
    directory.mkdir(parents=True, exist_ok=True)
    counts, issues = Counter(), {}
    started = time.perf_counter()
    consecutive_failures = 0
    for number, code in enumerate(targets, 1):
        path = directory / f"{code}.json.gz"
        expected = {**meta, "stock_code": code}
        if path.exists():
            try:
                with gzip.open(path, "rt", encoding="utf-8") as source:
                    cached = json.load(source)
                if cached.get("meta") == expected and isinstance(cached.get("rows"), list):
                    counts["reused"] += 1
                    continue
            except (OSError, ValueError, EOFError):
                counts["invalid_cache"] += 1
        try:
            rows, seen_keys, cursor, continuation = {}, set(), "", "N"
            for _ in range(30):
                body = kw._call("ka10080", "/api/dostk/chart",
                                {"stk_cd": code + "_AL", "tic_scope": "10", "upd_stkpc_tp": "1",
                                 "base_dt": payload["as_of"].replace("-", "")},
                                cont_yn=continuation, next_key=cursor)
                counts["pages"] += 1
                page = minute_page(body, code, payload["as_of"])
                previous = len(rows)
                for row in page:
                    if row[0] in rows and rows[row[0]] != row:
                        raise ValueError("minute_duplicate_mismatch")
                    rows[row[0]] = row
                if (page and page[-1][0][:8] < start.replace("-", "")) or body.get("cont-yn") != "Y":
                    break
                cursor = str(body.get("next-key") or "")
                if len(rows) == previous or not cursor or cursor in seen_keys:
                    raise ValueError("minute_pagination_stalled")
                seen_keys.add(cursor)
                continuation = "Y"
            else:
                raise ValueError("minute_page_limit_reached")
            selected = [rows[key] for key in sorted(rows)
                        if start.replace("-", "") <= key[:8] <= end.replace("-", "")]
            temporary = path.with_name(path.name + ".tmp")
            with gzip.open(temporary, "wt", encoding="utf-8") as output:
                json.dump({"meta": expected, "rows": selected}, output, separators=(",", ":"), allow_nan=False)
            temporary.replace(path)
            counts["fetched"] += 1
            counts["bars"] += len(selected)
            counts["empty"] += not selected
            consecutive_failures = 0
        except Exception as error:
            detail = str(error) if isinstance(error, ValueError) and str(error).startswith("minute_") else type(error).__name__
            issues[code] = detail
            counts["failed"] += 1
            consecutive_failures += 1
            emit("minute_fetch_error", code=code, kind=type(error).__name__, detail=detail)
            if consecutive_failures >= 3:
                write_json(OUTPUT / "minute_collection.json", {"meta": meta, "counts": dict(counts), "issues": issues})
                raise RuntimeError("minute collection paused after consecutive errors; completed stocks are reusable") from None
        if number % 25 == 0 or number == len(targets):
            status = {"meta": meta, "targets": len(targets), "processed": number,
                      "counts": dict(counts), "issues": issues, "seconds": round(time.perf_counter() - started, 1)}
            write_json(OUTPUT / "minute_collection.json", status)
            emit("minute_collection_progress", **{key: value for key, value in status.items() if key != "meta"})
    result = {"meta": meta, "targets": len(targets), "counts": dict(counts), "issues": issues,
              "seconds": round(time.perf_counter() - started, 1)}
    write_json(OUTPUT / "minute_collection.json", result)
    emit("minute_collection_completed", **{key: value for key, value in result.items() if key != "meta"})
    return result


def check_minute_prices(*, day=None, limit=None, codes=None):
    """Cross-check saved Kiwoom prices against Toss, preserving mismatches."""
    from stock import toss_api as toss

    raw = INPUT.read_bytes()
    payload = json.loads(raw)
    calendar = sorted({day for item in payload["stocks"].values() for day in item["dates"]})
    day = day or calendar[-2]
    target = datetime.fromisoformat(day + "T19:40:00+09:00")
    if day not in calendar[34:-1]:
        raise ValueError("price check date outside study period")
    meta = {"day": day, "input_sha256": hashlib.sha256(raw).hexdigest(), "toss_adjusted": True}
    path = OUTPUT / f"minute_price_checks_{day}.json"
    stored = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    checks = stored.get("checks", {}) if stored.get("meta") == meta else {}
    targets = sorted(payload["stocks"] if codes is None else codes)
    if not set(targets) <= payload["stocks"].keys():
        raise ValueError("unknown price check symbol")
    if limit is not None:
        if limit < 1:
            raise ValueError("price check limit must be positive")
        targets = targets[:limit]
    reused = 0
    for number, code in enumerate(targets, 1):
        if checks.get(code, {}).get("status") in {"matched", "mismatch"}:
            reused += 1
            continue
        check = {"status": "kiwoom_not_collected"}
        source = OUTPUT / "minutes" / f"{code}.json.gz"
        try:
            if source.exists():
                with gzip.open(source, "rt", encoding="utf-8") as stream:
                    saved = json.load(stream)
                source_meta = saved["meta"]
                if (source_meta.get("input_sha256") != meta["input_sha256"]
                        or source_meta.get("stock_code") != code or source_meta.get("market_scope") != "KRX+NXT"
                        or not source_meta.get("adjusted")):
                    raise ValueError("price_check_cache_basis_mismatch")
                bar = cutoff_bar(saved["rows"], day.replace("-", ""))
                check = {"status": "kiwoom_no_trade"}
                if bar:
                    rows = toss.get_candle_rows(code, interval="1m", count=5, before=target, adjusted=True)
                    valid = [(stamp, row) for row in rows
                             if (stamp := toss._parse_candle_dt(row.get("time"))) is not None
                             and stamp.date() == target.date() and stamp <= target
                             and math.isfinite(float(row["close"])) and float(row["close"]) > 0]
                    check = {"status": "toss_unavailable", "kiwoom_price": bar["Close"]}
                    if valid:
                        stamp, latest = max(valid, key=lambda pair: pair[0])
                        check = {"status": "matched" if latest["close"] == bar["Close"] else "mismatch",
                                 "kiwoom_price": bar["Close"], "toss_price": latest["close"],
                                 "kiwoom_last_bar_start": bar["last_bar_start"], "toss_bar_end": stamp.isoformat(),
                                 "kiwoom_adjustment_as_of": source_meta["adjustment_as_of"],
                                 "toss_adjustment_as_of": None,
                                 "checked_at": datetime.now(ZoneInfo("Asia/Seoul")).isoformat()}
        except Exception as error:
            check = {"status": "error", "kind": type(error).__name__}
            if getattr(error, "status_code", None) is not None:
                check["http_status"] = error.status_code
            if isinstance(error, ValueError) and str(error).startswith(("minute_", "price_check_")):
                check["detail"] = str(error)
        checks[code] = check
        if number % 25 == 0:
            write_json(path, {"meta": meta, "checks": checks})
            emit("minute_price_progress", processed=number, targets=len(targets),
                 counts=dict(Counter(item["status"] for item in checks.values())))
    result = {"meta": meta, "checks": checks}
    write_json(path, result)
    emit("minute_price_checks_completed", targets=len(targets), reused=reused,
         counts=dict(Counter(item["status"] for item in checks.values())))
    return result


def make_pools(smoke=False):
    raw = INPUT.read_bytes()
    payload = json.loads(raw)
    if payload["version"] != 2 or payload["market_scope"] != "KRX+NXT" or payload["include_as_of"]:
        raise ValueError("unexpected adjusted history basis")
    inputs = [raw] + [(ROOT / path).read_bytes() for path in
                     ("stock/overnight_technical.py", "research/v3_walkforward.py",
                      "stock/market_candidates.py")]
    fingerprint = hashlib.sha256(b"".join(inputs)).hexdigest()
    cache = OUTPUT / "pools.json"
    if not smoke and cache.exists():
        stored = json.loads(cache.read_text(encoding="utf-8"))
        if stored["fingerprint"] == fingerprint:
            emit("pools_reused", days=len(stored["days"]))
            return stored
    members = payload["stocks"]
    if smoke:
        members = dict(list(members.items())[:20])
    calendar = sorted({day for item in members.values() for day in item["dates"]})
    next_day = dict(zip(calendar, calendar[1:]))
    pools, frames = defaultdict(list), {}
    formed = 0
    start = time.perf_counter()
    for number, (code, item) in enumerate(sorted(members.items()), 1):
        frame = pd.DataFrame(item["values"], columns=["Open", "High", "Low", "Close", "Volume", "Value"],
                             index=pd.to_datetime(item["dates"]))
        if frame.empty or not frame.index.is_unique or not frame.index.is_monotonic_increasing:
            raise ValueError("history index invalid")
        frames[code] = frame
        positions = range(34, min(len(frame) - 1, 37)) if smoke else range(34, len(frame) - 1)
        for pos in positions:
            current = frame.iloc[pos]
            if min(current["Open"], current["High"], current["Low"], current["Close"]) <= 0 or current["Volume"] <= 0:
                continue
            if not current["Low"] <= min(current["Open"], current["Close"]) <= max(current["Open"], current["Close"]) <= current["High"]:
                continue
            technical = analyze_overnight_setup(frame.iloc[:pos + 1], current_price=float(current["Close"]))
            day = frame.index[pos].date().isoformat()
            pools[day].append({"stock_code": code, "position": pos, "candidate_pre_score": technical["score"],
                               "trading_value": float(current["Value"])})
            formed += 1
            if len(pools[day]) > 320:
                pools[day] = sorted(pools[day], key=candidate_rank)[:160]
        if number % 100 == 0:
            emit("history_progress", stocks=number, total=len(members), formed=formed,
                 seconds=round(time.perf_counter() - start, 1))
    days, outcomes, missing = {}, {}, Counter()
    for day, pool in sorted(pools.items()):
        days[day] = []
        for item in sorted(pool, key=candidate_rank)[:160]:
            code, pos = item["stock_code"], item["position"]
            frame = frames[code]
            row = h["_feature_row"](code, frame, pos)
            if row is None:
                raise ValueError("feature unavailable after valid preselection")
            current = frame.iloc[pos]
            row["trading_value"] = float(current["Value"])
            row["rsi14"] = round(row["rsi14"], 2)
            row["volume_ratio20"] = round(row["volume_ratio20"], 2)
            row["upper_wick_pct"] = max(float(current["High"] - max(current["Open"], current["Close"])), 0) / float(current["Close"]) * 100
            # The selection only receives values known on this date.
            outcome = {key: row.pop(key) for key in ("next_open", "next_open_return_pct", "price_gap_anomaly")}
            actual_eval_date = row.pop("eval_date")
            if actual_eval_date != next_day[day] or outcome["next_open"] <= 0 or outcome["price_gap_anomaly"]:
                missing["next_price_or_gap_anomaly"] += 1
                outcome = None
            outcomes[day + "|" + code] = outcome
            days[day].append(row)
    result = {"fingerprint": fingerprint, "as_of": payload["as_of"], "universe": len(members),
              "formed": formed, "days": days, "outcomes": outcomes, "next_day": next_day,
              "unavailable_outcomes": dict(missing)}
    if not smoke:
        write_json(cache, result)
    emit("pools_ready", stocks=len(members), formed=formed, days=len(days),
         missing=dict(missing), seconds=round(time.perf_counter() - start, 1))
    return result


def _mark_picks(data, day, picks):
    gross, net = [], []
    for pick in picks:
        outcome = data["outcomes"][day + "|" + pick["stock_code"]]
        value = ((outcome["next_open"] / pick["entry_close"] - 1) * 100) if outcome else None
        gross.append(value)
        net.append(estimated_domestic_net_return_pct(value, market_tag="[KRX]",
                                                    trade_date=data["next_day"][day]) if value is not None else None)
    complete = all(value is not None for value in net)
    return {
        "codes": [pick["stock_code"] for pick in picks],
        "scores": [pick["v3_score"] for pick in picks],
        "net_pct": sum(net) / len(net) if net and complete else (0.0 if not picks else None),
        "net_pcts": net, "gross_pcts": gross, "gain_pcts": [pick["stock_diff"] for pick in picks],
    }


def compare(data, smoke=False):
    all_days = sorted(data["days"])
    if not all_days:
        raise ValueError("comparison requires at least 35 historical bars and a following price")
    for pool in data["days"].values():
        for row in pool:
            row["above_ma5"] = row["entry_close"] > row["ma5"]
            row["upper_wick_pct"] = round(row["upper_wick_pct"], 2)
    daily, results = {}, {}
    selected_day_ranges = [all_days[:len(all_days)//3], all_days[len(all_days)//3:2*len(all_days)//3],
                           all_days[2*len(all_days)//3:]]
    for name, excluded in RULES.items():
        daily[name] = {}
        count = Counter()
        for day, pool in sorted(data["days"].items()):
            eligible = [row for row in pool if not excluded(row)]
            picks = h["select_v3_for_day"](eligible, weights=WEIGHTS, regular_threshold=75,
                                           max_regular_picks=2, minimum_daily_picks=1)
            count["examined"] += len(pool)
            count["filtered"] += len(pool) - len(eligible)
            marked = _mark_picks(data, day, picks)
            net, gross = marked["net_pcts"], marked["gross_pcts"]
            count["picked"] += len(picks)
            count["gain_10_picks"] += sum(pick["stock_diff"] >= 10 for pick in picks)
            count["up_picks"] += sum(value is not None and value > 0 for value in gross)
            count["individual_minus5"] += sum(value is not None and value <= -5 for value in net)
            count["emergency_picks"] += sum(pick["v3_tier"] == "emergency" for pick in picks)
            complete = all(value is not None for value in net)
            count["no_pick_days"] += not picks
            count["missing_days"] += not complete
            if picks and complete:
                count["at_least_one_up"] += any(value > 0 for value in gross)
                count["none_up"] += all(value <= 0 for value in gross)
            daily[name][day] = marked
        series = [daily[name][day]["net_pct"] for day in all_days]
        results[name] = {"counts": dict(count), "total": portfolio_risk(series),
                         "periods": [{"start": dates[0], "end": dates[-1],
                                      **portfolio_risk([daily[name][day]["net_pct"] for day in dates])}
                                     for dates in selected_day_ranges if dates]}
    for name in RULES:
        differences = [daily[name][day]["net_pct"] - daily["baseline"][day]["net_pct"]
                       for day in all_days if daily[name][day]["net_pct"] is not None
                       and daily["baseline"][day]["net_pct"] is not None]
        results[name]["difference_ci"] = block_ci(differences)
        results[name]["changed_days"] = sum(
            daily[name][day]["codes"] != daily["baseline"][day]["codes"] for day in all_days
        )
    if smoke:
        pool = data["days"][all_days[0]]
        assert not any(key in row for row in pool for key in ("next_open", "eval_date", "price_gap_anomaly"))
        item = next(iter(json.loads(INPUT.read_text(encoding="utf-8"))["stocks"].values()))
        frame = pd.DataFrame(item["values"], columns=["Open", "High", "Low", "Close", "Volume", "Value"],
                             index=pd.to_datetime(item["dates"]))
        altered = frame.copy()
        altered.iloc[36:] *= 10
        original_features = h["_feature_row"]("000001", frame, 35)
        altered_features = h["_feature_row"]("000001", altered, 35)
        outcome_fields = {"next_open", "next_open_return_pct", "price_gap_anomaly", "eval_date"}
        assert {key: value for key, value in original_features.items() if key not in outcome_fields} == {
            key: value for key, value in altered_features.items() if key not in outcome_fields}
        assert analyze_overnight_setup(frame.iloc[:36])["score"] == analyze_overnight_setup(altered.iloc[:36])["score"]
        for name, rows in daily.items():
            for day, chosen in rows.items():
                mapping = {row["stock_code"]: row for row in data["days"][day]}
                assert all(not RULES[name](mapping[code]) for code in chosen["codes"])
        emit("smoke_passed", cases=len(RULES))
    result = {"input_fingerprint": data["fingerprint"],
              "calculation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "selection_sha256": hashlib.sha256((ROOT / "stock/v3_scoring.py").read_bytes()).hexdigest(),
              "adjustment_as_of": data["as_of"], "universe": data["universe"],
              "start": all_days[0], "end": all_days[-1], "days": len(all_days),
              "results": results, "daily": daily,
              "limitations": ["current eligible universe, historical survivors only",
                              "same as-of adjusted daily history, no historical 19:40 snapshots",
                              "intraday flow, execution strength and themes unavailable",
                              "unchanged technical top160 preselection, unchanged V3 60/40 and 75 point baseline",
                              "uniform KRX estimated costs, no forced stop execution",
                              "all periods exploratory, no untouched independent test"]}
    write_json(OUTPUT / ("smoke.json" if smoke else "results.json"), result)
    emit("comparison_completed", days=len(all_days), cases=len(results),
         baseline=results["baseline"]["total"])


def score_study(data):
    """Compare fixed score grids and second-pick rules using the same daily pools."""
    dates = sorted(data["days"])
    if not dates:
        raise ValueError("score comparison requires prepared daily candidates")
    for pool in data["days"].values():
        for row in pool:
            row["_v3_axis_scores"] = h["v3_axis_scores"](row)
    periods = [dates[:len(dates)//3], dates[len(dates)//3:2*len(dates)//3], dates[2*len(dates)//3:]]
    policies = (
        ("one", None, None), ("two", None, None),
        ("second80", 80, None), ("second85", 85, None),
        ("gap2", 75, 2), ("gap5", 75, 5), ("gap10", 75, 10),
    )
    results, daily = {}, {}
    for liquidity, entry, trend in product(range(0, 101, 20), repeat=3):
        stability = 100 - liquidity - entry - trend
        if stability < 0:
            continue
        weights = {"trend": trend, "liquidity": liquidity, "entry": entry, "stability": stability, "source": 0}
        prefix = f"t{trend}_l{liquidity}_e{entry}_s{stability}"
        selections = {
            day: h["select_v3_for_day"](pool, weights=weights, regular_threshold=75,
                                        max_regular_picks=2, minimum_daily_picks=1)
            for day, pool in sorted(data["days"].items())
        }
        for policy, threshold, gap in policies:
            name = prefix + "_" + policy
            records = {}
            for day, chosen in selections.items():
                picks = chosen[:1]
                if policy != "one" and len(chosen) > 1:
                    if (threshold is None or chosen[1]["v3_score"] >= threshold) and (
                        gap is None or chosen[0]["v3_score"] - chosen[1]["v3_score"] <= gap
                    ):
                        picks = chosen
                records[day] = _mark_picks(data, day, picks)
            daily[name] = records
            results[name] = {
                "weights": weights, "pick_policy": policy,
                "total": portfolio_risk([records[day]["net_pct"] for day in dates]),
                "periods": [{"start": window[0], "end": window[-1],
                              **portfolio_risk([records[day]["net_pct"] for day in window])}
                             for window in periods if window],
                "picked": sum(len(mark["codes"]) for mark in records.values()),
                "up_picks": sum(value is not None and value > 0
                                for mark in records.values() for value in mark["gross_pcts"]),
                "up_days": sum(any(value is not None and value > 0 for value in mark["gross_pcts"])
                               for mark in records.values()),
                "two_pick_days": sum(len(mark["codes"]) == 2 for mark in records.values()),
                "individual_minus5": sum(value is not None and value <= -5
                                         for mark in records.values() for value in mark["net_pcts"]),
            }
    baseline = "t0_l60_e40_s0_two"
    first_end, second_end = len(dates)//3, 2*len(dates)//3
    train = list(range(max(0, first_end - 1)))
    validation = list(range(first_end, max(first_end, second_end - 1)))
    test = list(range(second_end, len(dates)))

    def earlier_choice(candidates, reference):
        chosen = choose_policy(candidates, reference,
                               lambda key: [daily[key][day]["net_pct"] for day in dates], train, validation)
        return {
            "reference": reference, "chosen": chosen,
            "reference_later": portfolio_risk([daily[reference][dates[i]]["net_pct"] for i in test]),
            "chosen_later": portfolio_risk([daily[chosen][dates[i]]["net_pct"] for i in test]),
        }

    trials = {
        "all_combinations": earlier_choice(list(results), baseline),
        "fixed_two_weights": earlier_choice([key for key in results if key.endswith("_two")], baseline),
        "fixed_one_weights": earlier_choice([key for key in results if key.endswith("_one")], "t0_l60_e40_s0_one"),
        "fixed_weights_count": earlier_choice([key for key in results if key.startswith("t0_l60_e40_s0_")], baseline),
    }
    approved = "t{trend}_l{liquidity}_e{entry}_s{stability}_two".format(**V3_DEFAULT_WEIGHTS)
    output = {
        "input_fingerprint": data["fingerprint"], "universe": data["universe"], "days": len(dates),
        "calculation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "adjustment_as_of": data.get("as_of"),
        "start": dates[0], "end": dates[-1], "baseline": baseline, "results": results, "daily": daily,
        "approved_policy": {"case": approved, "weights": dict(V3_DEFAULT_WEIGHTS),
                            "regular_threshold": 75, "max_regular_picks": 2},
        "chronological_trial": {"trials": trials, "train_dates": [dates[i] for i in train],
                                "validation_dates": [dates[i] for i in validation],
                                "later_dates": [dates[i] for i in test]},
        "selection_sha256": hashlib.sha256((ROOT / "stock/v3_scoring.py").read_bytes()).hexdigest(),
        "limitations": ["same current-universe daily bars and technical top160 as the risk study",
                        "historical flow, execution strength, themes and 19:40 snapshots unavailable",
                        "all dates previously inspected; chronological trial is not an untouched test",
                        "score points are not calibrated probabilities; no production policy update"],
    }
    write_json(OUTPUT / "score_results.json", output)
    emit("score_comparison_completed", cases=len(results), days=len(dates),
         chronological_choices={key: value["chosen"] for key, value in trials.items()})
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--scores", action="store_true")
    parser.add_argument("--collect-minutes", action="store_true")
    parser.add_argument("--check-prices", action="store_true")
    parser.add_argument("--check-date")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--codes", nargs="+")
    args = parser.parse_args()
    INPUT, OUTPUT = args.input.resolve(), args.output.resolve()
    if sum((args.scores, args.collect_minutes, args.check_prices)) > 1:
        parser.error("select one study action")
    if args.collect_minutes:
        collect_minutes(limit=args.limit, codes=args.codes)
    elif args.check_prices:
        check_minute_prices(day=args.check_date, limit=args.limit, codes=args.codes)
    else:
        prepared = make_pools(args.smoke)
        if args.scores:
            score_study(prepared)
        else:
            compare(prepared, args.smoke)
