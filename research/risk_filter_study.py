"""Offline comparison of existing chase filters using the saved adjusted market bars."""
from collections import Counter, defaultdict
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from research.candidate_mix_simulation import helpers, portfolio_risk, block_ci, write_json, WEIGHTS
from stock.market_candidates import candidate_rank
from stock.overnight_technical import analyze_overnight_setup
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
            net, gross = [], []
            for pick in picks:
                outcome = data["outcomes"][day + "|" + pick["stock_code"]]
                value = ((outcome["next_open"] / pick["entry_close"] - 1) * 100) if outcome else None
                gross.append(value)
                net.append(estimated_domestic_net_return_pct(value, market_tag="[KRX]",
                                                            trade_date=data["next_day"][day]) if value is not None else None)
                count["picked"] += 1
                count["gain_10_picks"] += pick["stock_diff"] >= 10
                count["up_picks"] += value is not None and value > 0
                count["individual_minus5"] += net[-1] is not None and net[-1] <= -5
                count["emergency_picks"] += pick["v3_tier"] == "emergency"
            complete = all(value is not None for value in net)
            daily_net = sum(net) / len(net) if net and complete else (0.0 if not picks else None)
            count["no_pick_days"] += not picks
            count["missing_days"] += not complete
            if picks and complete:
                count["at_least_one_up"] += any(value > 0 for value in gross)
                count["none_up"] += all(value <= 0 for value in gross)
            daily[name][day] = {"codes": [pick["stock_code"] for pick in picks], "net_pct": daily_net,
                                "gross_pcts": gross, "gain_pcts": [pick["stock_diff"] for pick in picks]}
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    INPUT, OUTPUT = args.input.resolve(), args.output.resolve()
    compare(make_pools(args.smoke), args.smoke)
