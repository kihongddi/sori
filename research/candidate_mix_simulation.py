"""Offline research only: never changes operational weights, schedules or databases.

Fetch mode reads public market candles using the existing configured read-only
client. Only price bars are saved. Simulation reuses pure SORI functions without
importing its database/configuration stack. Outputs are research artifacts.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import itertools
import json
import logging
import math
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from stock.v3_scoring import V3_MAX_DAILY_GAIN, V3_MA5_WARNING_PREFIXES
OUT = ROOT / "research" / "candidate_mix_results"
ORIGINAL = ROOT / "research" / "archive" / "data" / "v3_daily_bar_candidates_2025-01-01_2026-08-20.json"
SOURCES = ("leader", "pullback", "cooldown", "large_value", "momentum")
# 이전 실험을 재현하는 고정 비교 기준이며 현재 V3 기본 비중과 구분한다.
WEIGHTS = {"trend": 0, "liquidity": 60, "entry": 40, "stability": 0, "source": 0}


def pure_functions(path: Path, names: set[str], namespace: dict) -> dict:
    """Reuse audited computation only; no top-level application side effects."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes} == names
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


def helpers() -> dict:
    names = {"_safe_float", "_bounded", "_normalise_history", "_rsi", "_atr_pct", "_pct",
             "_feature_row", "_source_memberships", "_rank_source", "_piecewise_score",
             "v3_axis_scores", "v3_hard_block_reasons", "score_v3_row",
             "_emergency_risk_rank", "select_v3_for_day"}
    scoring = {"_safe_float", "_bounded", "_piecewise_score", "v3_axis_scores",
               "v3_hard_block_reasons", "score_v3_row", "_emergency_risk_rank", "select_v3_for_day"}
    namespace = {"pd": pd, "math": math, "Any": Any, "AXES": tuple(WEIGHTS),
                 "V3_MAX_DAILY_GAIN": V3_MAX_DAILY_GAIN,
                 "V3_MA5_WARNING_PREFIXES": V3_MA5_WARNING_PREFIXES}
    pure_functions(ROOT / "stock/theme_diversify.py", {"theme_key", "select_with_theme_diversify"}, namespace)
    pure_functions(ROOT / "stock/v3_scoring.py", scoring, namespace)
    return pure_functions(ROOT / "research/v3_walkforward.py", names - scoring, namespace)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def fetch() -> None:
    """Bounded single-token session, paced requests; authentication failure aborts."""
    logging.disable(logging.CRITICAL)
    from stock import toss_api as api

    payload = json.loads(ORIGINAL.read_text(encoding="utf-8"))
    codes = sorted({r["stock_code"] for r in payload["candidate_rows"]})
    path = OUT / "daily_candles.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
        "origin": "Toss adjusted daily candles", "codes": {}, "errors": {},
        "universe": "199 codes present in previously selected historical candidates; survivorship biased",
    }
    token = api.get_access_token()
    # Do not repeatedly issue tokens and invalidate the operational bot's token.
    api.get_access_token = lambda **kwargs: token
    requests_made = 0
    for index, code in enumerate(codes, 1):
        if code in saved["codes"]:
            continue
        before = "2026-08-21T23:59:59+09:00"
        bars, seen, complete = [], set(), False
        try:
            for _ in range(4):
                for attempt in range(3):
                    try:
                        result = api._request("GET", "/api/v1/candles", params={
                            "symbol": code, "interval": "1d", "count": 200,
                            "before": before, "adjusted": "true"}, timeout=10, max_attempts=1)
                        break
                    except api.TossApiError as exc:
                        if exc.status_code != 429 or attempt == 2:
                            raise
                        # Preserve the same authentication session and obey a
                        # longer server deadline if reported by the client.
                        deadline = max((v[0] for v in api._RATE_STATE.values()), default=0)
                        delay = max(60.0, deadline-time.monotonic())
                        print("FETCH_COOLDOWN", round(delay), "seconds", flush=True)
                        while delay > 0:
                            part = min(delay, 30.0)
                            time.sleep(part)
                            delay -= part
                requests_made += 1
                page = result.get("candles", [])
                if not isinstance(page, list) or not page:
                    complete = True
                    break
                for row in page:
                    ts = str(row.get("timestamp") or "")
                    if not ts or ts in seen:
                        continue
                    seen.add(ts)
                    bars.append({"date": ts[:10], **{
                        key: float(row.get(field) or 0) for key, field in (
                            ("Open", "openPrice"), ("High", "highPrice"),
                            ("Low", "lowPrice"), ("Close", "closePrice"), ("Volume", "volume"))}})
                cursor = result.get("nextBefore")
                if min(seen)[:10] <= "2024-09-01" or not cursor:
                    complete = True
                    break
                if cursor == before:
                    raise ValueError("repeated cursor")
                before = cursor
                time.sleep(1.0)
            if not complete:
                raise ValueError("history cap reached")
            saved["codes"][code] = sorted(bars, key=lambda x: x["date"])
            saved["errors"].pop(code, None)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            saved["errors"][code] = {"type": type(exc).__name__, "http": status}
            if status in (401, 403, 429):
                write_json(path, saved)
                print("FETCH_STOP", status, "no automatic token reissue", flush=True)
                break
        saved["retrieved_at"] = datetime.now().isoformat()
        write_json(path, saved)
        if index % 10 == 0 or index == len(codes):
            print("FETCH", index, "/", len(codes), "saved", len(saved["codes"]),
                  "errors", len(saved["errors"]), "requests", requests_made, flush=True)
        time.sleep(1.0)


def fetch_public() -> None:
    """Independent public daily-price route, with no account authentication."""
    import requests
    payload=json.loads(ORIGINAL.read_text(encoding='utf-8'))
    codes=sorted({r['stock_code'] for r in payload['candidate_rows']})
    path=OUT/'public_daily_candles.json'
    saved=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
        'origin':'Naver siseJson public daily bars; corporate-action adjustment not independently certified',
        'universe':'199 previously observed candidate codes, survivor biased','codes':{},'errors':{}}
    with requests.Session() as session:
        for index,code in enumerate(codes,1):
            if code in saved['codes']: continue
            try:
                response=session.get('https://api.finance.naver.com/siseJson.naver',params={
                    'symbol':code,'requestType':'1','startTime':'20240901','endTime':'20260821',
                    'timeframe':'day'},timeout=12)
                response.raise_for_status()
                raw=ast.literal_eval(response.text.strip())
                if not isinstance(raw,list) or len(raw)<2: raise ValueError('no bars')
                bars=[]
                for row in raw[1:]:
                    stamp=datetime.strptime(str(row[0]),'%Y%m%d').date().isoformat()
                    bars.append(dict(date=stamp,**{k:float(v) for k,v in zip(
                        ('Open','High','Low','Close','Volume'),row[1:6])}))
                if len({r['date'] for r in bars})!=len(bars): raise ValueError('duplicate dates')
                saved['codes'][code]=sorted(bars,key=lambda r:r['date'])
                saved['errors'].pop(code,None)
            except Exception as exc:
                saved['errors'][code]={'type':type(exc).__name__}
                if getattr(getattr(exc,'response',None),'status_code',None) in (403,429):
                    write_json(path,saved)
                    print('PUBLIC_FETCH_STOP access/rate limit',flush=True)
                    break
            saved['retrieved_at']=datetime.now().isoformat()
            if index%10==0 or index==len(codes):
                write_json(path,saved)
                print('PUBLIC_FETCH',index,'/',len(codes),'saved',len(saved['codes']),flush=True)
            time.sleep(0.3)
    write_json(path,saved)


def allocations(units: tuple[int, ...], budget: int) -> tuple[int, ...]:
    raw = [budget * n / sum(units) for n in units]
    out = [int(n) for n in raw]
    for i in sorted(range(len(units)), key=lambda i: (-(raw[i] - out[i]), i))[:budget - sum(out)]:
        out[i] += 1
    return tuple(out)


def source_grid(count: int = 5, units: int = 10) -> list[tuple[int, ...]]:
    """All compositions; no exponential list of discarded combinations."""
    if count == 1:
        return [(units,)]
    return [(head, *tail) for head in range(units + 1)
            for tail in source_grid(count - 1, units - head)]


def mix(pools: list[list[int]], quotas: tuple[int, ...], budget: int, *, refill: bool = True) -> list[int]:
    """Per-source new admissions, then fair refill among enabled sources."""
    chosen, seen, positions, admitted = [], set(), [0] * len(pools), [0] * len(pools)
    def add(i: int) -> bool:
        while positions[i] < len(pools[i]):
            row = pools[i][positions[i]]
            positions[i] += 1
            if row not in seen:
                seen.add(row); chosen.append(row); admitted[i] += 1
                return True
        return False
    while len(chosen) < budget:
        progress = False
        for i in range(len(pools)):
            if admitted[i] < quotas[i] and len(chosen) < budget:
                progress |= add(i)
        if not progress:
            break
    while refill and len(chosen) < budget:
        progress = False
        for i in range(len(pools)):
            if quotas[i] and len(chosen) < budget:
                progress |= add(i)
        if not progress:
            break
    return chosen


def net_return(entry: float, exit_price: float, sell_date: str, extra_pct: float = 0) -> float:
    # Current standard KRX commission used uniformly, not historical promotions.
    fee = 0.00015
    tax = 0.002 if sell_date >= "2026-01-01" else 0.0015
    return ((exit_price * (1 - fee - tax)) / (entry * (1 + fee)) - 1) * 100 - extra_pct


def summary(values: list[float | None]) -> dict:
    valid = [v for v in values if v is not None]
    equity = peak = 1.0
    mdd = 0.0
    for v in valid:
        equity *= 1 + v / 100
        peak = max(peak, equity)
        mdd = min(mdd, (equity / peak - 1) * 100)
    return {"days": len(values), "priced_days": len(valid), "missing_days": len(values)-len(valid),
            "mean_pct": statistics.mean(valid) if valid else None,
            "median_pct": statistics.median(valid) if valid else None,
            "win_rate_pct": sum(v > 0 for v in valid) / len(valid) * 100 if valid else None,
            "compound_pct": (equity-1)*100, "close_to_open_mdd_pct": mdd,
            "worst_day_pct": min(valid) if valid else None}


def block_ci(values: list[float], seed: int = 20260915) -> list[float | None]:
    if len(values) < 10:
        return [None, None]
    rng = np.random.default_rng(seed)
    a = np.asarray(values)
    starts = rng.integers(0, len(a), size=(2000, math.ceil(len(a)/5)))
    indexes = (starts[..., None] + np.arange(5)) % len(a)
    estimates = a[indexes.reshape(2000, -1)[:, :len(a)]].mean(axis=1)
    return [float(x) for x in np.quantile(estimates, [0.025, 0.975])]


def select_array(scores, safe, risk_penalty, mask, threshold, top_n):
    """Vectorized existing V3 selection; rows already sorted by descending value."""
    regular = mask & safe & (scores >= threshold)
    first = np.argmax(np.where(regular, scores, -np.inf), axis=1)
    has_regular = regular.any(axis=1)
    reserve = mask & safe
    safe_first = np.argmax(np.where(reserve, scores, -np.inf), axis=1)
    emergency = np.argmax(np.where(mask, -risk_penalty*1000+scores, -np.inf), axis=1)
    first = np.where(has_regular, first, np.where(reserve.any(axis=1),safe_first,emergency))
    first = np.where(mask.any(axis=1), first, -1)
    second_mask = regular.copy()
    second_mask[np.arange(len(first)), first] = False
    second = np.argmax(np.where(second_mask, scores, -np.inf), axis=1)
    second = np.where(second_mask.any(axis=1) & (top_n == 2),second,-1)
    return first, second


def choose_policy(candidates, current, returns, train, validation):
    """Compare only known windows; never trade higher drawdown for higher return."""
    windows = (train, validation)
    def metrics(pair):
        values = np.asarray(returns(pair), dtype=float)
        result = []
        for indexes in windows:
            v = values[indexes]
            if not len(v) or not np.isfinite(v).all() or np.any(v <= -100):
                return None
            equity = np.r_[1.0, np.cumprod(1 + v / 100)]
            mdd = float(np.min(equity / np.maximum.accumulate(equity) - 1))
            result.append((float(np.log1p(v / 100).sum()), mdd))
        return result
    reference = metrics(current)
    if reference is None:
        return current
    eligible = []
    for pair in set(candidates) | {current}:
        stats = metrics(pair)
        if stats is not None and all(s[1] + 1e-12 >= r[1] for s, r in zip(stats, reference)):
            eligible.append((pair, stats))
    shortlist = sorted(eligible, key=lambda item: (-item[1][0][0], item[0] != current, item[0]))[:10]
    best, stats = min(shortlist, key=lambda item: (-item[1][1][0], item[0] != current, item[0]))
    return best if stats[1][0] > reference[1][0] + 1e-12 else current


def daily_volume_features(candles: dict) -> dict:
    """Prior-window comparisons exclude today's bar and all future bars."""
    lookup={}
    for code,bars in candles.items():
        frame=pd.DataFrame(bars).sort_values('date')
        volume=pd.to_numeric(frame['Volume'],errors='coerce')
        previous=volume.shift(1)
        peaks={p:previous.rolling(p,min_periods=p).max().to_numpy() for p in (5,20,60)}
        for i,(day,current,prev) in enumerate(zip(frame['date'],volume,previous)):
            lookup[(day,code)]={'volume':float(current),
                'increase':float(current-prev) if np.isfinite(current-prev) else 0.0,
                'multiple':float(current/prev) if np.isfinite(current) and prev>0 else 0.0,
                **{f'record{p}':float(current/values[i]) if np.isfinite(current) and values[i]>0 else 0.0
                   for p,values in peaks.items()}}
    return lookup


def volume_proxies(rows: list[dict], candles: dict) -> tuple[list[dict], dict]:
    """KRX full-day approximation, NOT historical broker ranking responses."""
    lookup=daily_volume_features(candles)
    by_day=defaultdict(list)
    for original in rows:
        row=dict(original,candidate_sources=list(original.get('candidate_sources',[])))
        f=lookup.get((row['rec_date'],row['stock_code']),{})
        row['_volume_delta']=f.get('increase',0.0)
        row['_record_ratio']=f.get('record5',0.0)
        row['_surge_eligible']=bool(f.get('volume',0)>=5000 and f.get('multiple',0)>1)
        row['_record_eligible']=bool(f.get('volume',0)>=5000 and row['_record_ratio']>1)
        by_day[row['rec_date']].append(row)
    counts=Counter(); new_only=0
    for day in by_day.values():
        for source,flag,rank in (
            ('volume_surge_proxy','_surge_eligible','_volume_delta'),
            ('volume_record_proxy','_record_eligible','_record_ratio')):
            selected=sorted((r for r in day if r[flag]),key=lambda r:(-r[rank],-r['trading_value'],r['stock_code']))[:30]
            for row in selected:
                row['candidate_sources'].append(source)
                counts[source]+=1
        new_only+=sum(bool(r['candidate_sources']) and all(s.endswith('_proxy') for s in r['candidate_sources']) for r in day)
    return [r for day in by_day.values() for r in day],{
        'label':'일봉 재구성, 당시 API 목록 아님',
        'surge':'current volume >=5000 and >previous day; top30 by absolute increase within fixed199',
        'record':'current volume >=5000 and >max of previous5 complete bars; top30 by ratio within fixed199',
        'source_score':'existing candidate_source retained; proxy-only rows retain broad_fallback score',
        'counts':dict(counts),'new_only_rows':new_only}


def joint_run(original_only: bool = True, refill: bool = False, *, proxies: bool = False, mix_units: int = 10) -> dict:
    """Two starting orders, coordinate search; test is never an optimisation input."""
    h=helpers(); rows,metadata=load_rows(h,original_only)
    sources=SOURCES
    if proxies:
        raw=json.loads((OUT/'public_daily_candles.json').read_text(encoding='utf-8'))
        rows,proxy_metadata=volume_proxies(rows,raw['codes'])
        metadata={**metadata,'volume_proxies':proxy_metadata}
        sources+=('volume_surge_proxy','volume_record_proxy')
    by_day=defaultdict(list)
    for r in rows:
        by_day[r['rec_date']].append(r)
    dates=sorted(by_day); n=len(dates); width=max(map(len,by_day.values()))
    axes=np.zeros((n,width,5)); penalty=np.zeros((n,width)); risk=np.zeros((n,width))
    safe=np.zeros((n,width),bool); valid=np.zeros((n,width),bool); outcomes=np.full((n,width),np.nan)
    source_units=source_grid(len(sources),mix_units)
    score_units=[x for x in itertools.product(range(6),repeat=5) if sum(x)==5]
    rules=[(w,t,k) for w in range(len(score_units)) for t in (60,70,75,80,85) for k in (1,2)]
    if mix_units%5:
        raise ValueError('mix_units must be divisible by five for a matched baseline')
    baseline_mix=source_units.index((mix_units//5,)*5+(0,)*(len(sources)-5))
    baseline_rule=rules.index((score_units.index((0,3,2,0,0)),75,2))
    masks=np.zeros((len(source_units),n,width),bool)
    fallback_counts=Counter()
    codes=[]; eligible_counts=[]
    for d,day in enumerate(dates):
        rs=sorted(by_day[day],key=lambda r:(-r['trading_value'],r['stock_code']))
        codes.append([r['stock_code'] for r in rs])
        lookup={id(r):j for j,r in enumerate(rs)}
        pools=[]
        for source in sources:
            members=[r for r in rs if source in r.get('candidate_sources',[])]
            if source.endswith('_proxy'):
                key='_volume_delta' if source=='volume_surge_proxy' else '_record_ratio'
                members=sorted(members,key=lambda r:(-r[key],-r['trading_value'],r['stock_code']))
            else:
                members=h['_rank_source'](members,source)
            pools.append([lookup[id(r)] for r in members])
        eligible_counts.append(len({i for pool in pools for i in pool}))
        for j,r in enumerate(rs):
            # Explicit feature whitelist means outcomes cannot affect selection.
            f={k:r[k] for k in ('stock_code','entry_close','stock_diff','trading_value','volume_ratio20',
                'return_5d_pct','return_20d_pct','above_ma20','ma5_above_ma20','ma20_above_ma50',
                'near_high_pct','close_position_pct','rsi14','atr_pct','candidate_source') if k in r}
            axis=h['v3_axis_scores'](f); axes[d,j]=[axis[a] for a in WEIGHTS]
            hard=h['v3_hard_block_reasons'](f); safe[d,j]=not hard
            valid[d,j]=h['_safe_float'](r.get('stock_diff')) < V3_MAX_DAILY_GAIN
            risk[d,j]=h['_emergency_risk_rank']({'v3_hard_block_reasons':hard,'v3_score':0})[0]
            penalty[d,j]=max(0,r['stock_diff']-7)*2.5
            if (not r['price_gap_anomaly'] and r['entry_close']>0 and r['next_open']>0
                    and r['eval_date']>day and (d+1==n or r['eval_date']==dates[d+1])):
                outcomes[d,j]=net_return(r['entry_close'],r['next_open'],r['eval_date'])
        for i,u in enumerate(source_units):
            ids=mix(pools,allocations(u,80),80,refill=refill)
            if not ids:
                ids=[0]
                fallback_counts[i]+=1
            masks[i,d,ids]=True
    scores=np.asarray([np.round(np.clip(np.sum(axes*np.asarray(w),axis=2)/5-penalty,0,100),4) for w in score_units])
    train_end,val_end=int(n*.6),int(n*.8)
    train=list(range(train_end-1)); validation=list(range(train_end,val_end-1)); test=list(range(val_end,n))
    cache={}; log=[]
    def evaluate(m,r):
        key=(m,r)
        if key not in cache:
            wi,threshold,count=rules[r]
            first,second=select_array(scores[wi],safe,risk,masks[m]&valid,threshold,count)
            values=outcomes[np.arange(n),first].copy()
            values[first < 0] = np.nan
            has=second>=0
            values[has]=(values[has]+outcomes[np.arange(n)[has],second[has]])/2
            cache[key]=(values,first,second)
        return cache[key]
    def objective(pair,ix):
        v=evaluate(*pair)[0][ix]
        return float(np.log1p(v/100).sum()) if np.isfinite(v).all() else -math.inf
    def choose(candidates,current):
        return choose_policy(candidates,current,lambda p:evaluate(*p)[0],train,validation)
    paths=[]
    for order in [('mix','score'),('score','mix')]:
        current=(baseline_mix,baseline_rule); history=[]
        for iteration in range(4):
            previous=current
            for axis in order:
                candidates=([(m,current[1]) for m in range(len(source_units))] if axis=='mix'
                            else [(current[0],r) for r in range(len(rules))])
                proposal=choose(candidates,current)
                # Retain current policy if validation does not strictly improve.
                if objective(proposal,validation)>objective(current,validation)+1e-12:
                    current=proposal
                history.append({'iteration':iteration+1,'axis':axis,'pair':list(current)})
            print('JOINT',order,iteration+1,'unique pairs',len(cache),flush=True)
            if current==previous: break
        paths.append({'order':order,'pair':current,'history':history})
    chosen=min([p['pair'] for p in paths],key=lambda p:(-objective(p,validation),p))
    def pack(pair):
        m,r=pair; w,t,k=rules[r]; v=evaluate(*pair)[0]
        clean=lambda ix:[None if not math.isfinite(float(v[i])) else float(v[i]) for i in ix]
        return {'source_percent':[x*100/mix_units for x in source_units[m]],'source_caps':list(allocations(source_units[m],80)),
                'score_weights':dict(zip(WEIGHTS,[x*20 for x in score_units[w]])),
                'threshold':t,'max_picks':k,'no_source_fallback_days':fallback_counts[m],
                'train':summary(clean(train)),
                'validation':summary(clean(validation)),'test':summary(clean(test))}
    base_values=evaluate(baseline_mix,baseline_rule)[0]
    picked,first,second=evaluate(*chosen)
    paired=[float(picked[i]-base_values[i]) for i in test if np.isfinite(picked[i]) and np.isfinite(base_values[i])]
    # Automatic small corrections: nearest single-transfer source/weight neighbors,
    # fixed threshold/pick cap, 20-session checks, 120 train + 40 validation + gap.
    current=chosen; updates=[]; adaptive=[]
    def local_choose(candidates,current,ti,vi):
        proposal=choose_policy(candidates,current,lambda p:evaluate(*p)[0],ti,vi)
        if proposal==current: return current
        old=evaluate(*current)[0][vi]; new=evaluate(*proposal)[0][vi]
        if not (np.isfinite(old).all() and np.isfinite(new).all()): return current
        ci=block_ci(list(new-old))
        return proposal if ci[0] is not None and ci[0]>0 else current
    for i in test:
        if i>val_end and (i-val_end)%20==0:
            ti=list(range(i-161,i-41)); vi=list(range(i-41,i-1)); old=current
            m,r=current; w,t,k=rules[r]
            neighbors=[(j,r) for j,u in enumerate(source_units) if sum(abs(a-b) for a,b in zip(u,source_units[m]))<=2]
            current=local_choose(neighbors,current,ti,vi)
            m,r=current; w,t,k=rules[r]
            neighbors=[(m,j) for j,(nw,nt,nk) in enumerate(rules) if nt==t and nk==k and
                       sum(abs(a-b) for a,b in zip(score_units[nw],score_units[w]))<=2]
            current=local_choose(neighbors,current,ti,vi)
            if current!=old: updates.append({'date':dates[i],'latest_learning_date':dates[i-2],
                                             'old':list(old),'new':list(current)})
        value=evaluate(*current)[0][i]
        adaptive.append(None if not np.isfinite(value) else float(value))
    base_pair=(baseline_mix,baseline_rule)
    mix_only=choose([(m,baseline_rule) for m in range(len(source_units))],base_pair)
    score_only=choose([(baseline_mix,r) for r in range(len(rules))],base_pair)
    candidate_test=pack(chosen)['test']; baseline_test=pack(base_pair)['test']
    test_gate=(candidate_test['missing_days']==0 and baseline_test['missing_days']==0
               and candidate_test['compound_pct']>baseline_test['compound_pct']+1e-10
               and candidate_test['close_to_open_mdd_pct']+1e-10>=baseline_test['close_to_open_mdd_pct'])
    output={'status':'RESEARCH_ONLY','metadata':metadata,'refill':refill,'budget':80,
            'source_order':sources,'mix_step_percent':100/mix_units,
            'drawdown_policy':'no worsening in both training and validation versus current policy; no test reselection',
            'final_test_return_drawdown_gate_passed':test_gate,
            'rows':len(rows),'days':n,'from':dates[0],'to':dates[-1],
            'uncapped_eligible_counts':{'min':min(eligible_counts),'max':max(eligible_counts),
                'mean':statistics.mean(eligible_counts),'days_over_45':sum(x>45 for x in eligible_counts),
                'days_over_80':sum(x>80 for x in eligible_counts)},
            'split_dates':{'train':[dates[train[0]],dates[train[-1]]],
                           'validation':[dates[validation[0]],dates[validation[-1]]],
                           'test':[dates[test[0]],dates[test[-1]]]},
            'mix_options':len(source_units),'score_options':len(rules),'unique_evaluated_pairs':len(cache),
            'baseline':pack(base_pair),'mix_only':pack(mix_only),'score_only':pack(score_only),
            'paths':[{**p,'history':[{**step,'result':pack(tuple(step['pair']))} for step in p['history']],
                      'result':pack(p['pair'])} for p in paths],'chosen':pack(chosen),
            'test_improvement_ci95_pct':block_ci(paired),'adaptive_test':summary(adaptive),'adaptive_updates':updates,
            'sensitivity':{str(c):summary([float(picked[i]-c) if np.isfinite(picked[i]) else None for i in test]) for c in (0,0.1,0.3,0.5)},
            'test_daily': [
                {'date': dates[i],
                 'codes': ([codes[i][first[i]]] if first[i] >= 0 else []) + (
                     [codes[i][second[i]]] if second[i] >= 0 else []),
                 'net_return_pct': float(picked[i]) if np.isfinite(picked[i]) else None}
                for i in test
            ]}
    name=('joint_capped' if original_only else 'joint_uncapped')+('_refill' if refill else '_no_refill')+'_drawdown_guard'
    if proxies or mix_units!=10:
        name+=('_volume_proxies' if proxies else '_five_sources')+f'_step{100//mix_units}'
    write_json(OUT/(name+'.json'),output)
    print('JOINT_RESULT',name,json.dumps({k:v for k,v in output.items() if k not in ('paths','test_daily')},ensure_ascii=False),flush=True)
    return output


def load_rows(h: dict, original_only: bool = False) -> tuple[list[dict], dict]:
    public=OUT/'public_daily_candles.json'
    path = public if public.exists() else OUT / "daily_candles.json"
    if original_only or not path.exists():
        p = json.loads(ORIGINAL.read_text(encoding="utf-8"))
        return p["candidate_rows"], {"mode": "previously_capped", "input_sha256": hashlib.sha256(ORIGINAL.read_bytes()).hexdigest()}
    p = json.loads(path.read_text(encoding="utf-8"))
    fingerprint=hashlib.sha256(path.read_bytes()+(ROOT/'research/v3_walkforward.py').read_bytes()).hexdigest()
    cache_path=OUT/'reconstructed_features.json'
    if cache_path.exists():
        cached=json.loads(cache_path.read_text(encoding='utf-8'))
        if cached.get('fingerprint')==fingerprint:
            return cached['rows'],cached['metadata']
    rows = []
    for code, bars in p["codes"].items():
        frame = h["_normalise_history"](pd.DataFrame(bars).set_index("date"))
        for pos, ts in enumerate(frame.index[:-1]):
            if "2025-01-01" <= ts.date().isoformat() <= "2026-08-20":
                row = h["_feature_row"](code, frame, pos)
                if row:
                    row["candidate_sources"] = h["_source_memberships"](row)
                    row["candidate_source"] = next(iter(row["candidate_sources"]), "broad_fallback")
                    rows.append(row)
    metadata={"mode": "uncapped_daily_reconstruction", "codes": len(p["codes"]),
                  "provider":p.get('origin'),
                  "fetch_errors": p["errors"], "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    write_json(cache_path,{'fingerprint':fingerprint,'rows':rows,'metadata':metadata})
    return rows,metadata


def run(original_only: bool = False, refill: bool = True) -> dict:
    h = helpers()
    rows, metadata = load_rows(h, original_only)
    by_day = defaultdict(list)
    features = {"stock_code", "entry_close", "trading_value", "stock_diff", "prev_day_pct",
                "return_5d_pct", "return_20d_pct", "volume_ratio20", "above_ma20", "ma5_above_ma20",
                "ma20_above_ma50", "near_high_pct", "close_position_pct", "rsi14", "atr_pct",
                "candidate_source", "candidate_sources"}
    outcomes, available_dates = {}, defaultdict(set)
    for r in rows:
        key = (r["rec_date"], r["stock_code"])
        if key in outcomes:
            raise ValueError("duplicate date/code")
        outcomes[key] = r
        available_dates[r["stock_code"]].add(r["rec_date"])
        item = {k:v for k,v in r.items() if k in features}
        item["_v3_axis_scores"] = h["v3_axis_scores"](item)
        by_day[r["rec_date"]].append(item)
    dates = sorted(by_day)
    # 126 positive allocations in 10% steps plus five source-only controls.
    # Budgets are searched separately, not selected using the test period.
    configs = [x for x in itertools.product(range(1, 7), repeat=5) if sum(x) == 10]
    configs += [tuple(10 if j == i else 0 for j in range(5)) for i in range(5)]
    baseline = configs.index((2, 2, 2, 2, 2))
    policies, signatures, selection_examples = {}, {}, {}
    anomaly_selections = Counter()
    for budget in (45, 80):
        matrix = [[] for _ in configs]
        sigs = [[] for _ in configs]
        for d_index, d in enumerate(dates):
            day = by_day[d]
            index = {id(r):i for i,r in enumerate(day)}
            pools = [[index[id(r)] for r in h["_rank_source"](
                [r for r in day if src in r.get("candidate_sources", [])], src)] for src in SOURCES]
            cached = {}
            for i, config in enumerate(configs):
                ids = mix(pools, allocations(config, budget), budget, refill=refill)
                # Current minimum-one fallback, only among available same-day rows.
                if not ids and day:
                    ids = [max(range(len(day)), key=lambda j: day[j]["trading_value"])]
                key = tuple(sorted(ids))
                if key not in cached:
                    chosen = h["select_v3_for_day"]([day[j] for j in key], weights=WEIGHTS,
                        regular_threshold=75, max_regular_picks=2, minimum_daily_picks=1)
                    returns, invalid = [], False
                    for pick in chosen:
                        original = outcomes[(d, pick["stock_code"])]
                        entry, exit_price = original["entry_close"], original["next_open"]
                        # Unknown/corporate-action outcomes never alter selection or cause replacement.
                        if (entry <= 0 or exit_price <= 0 or original["price_gap_anomaly"]
                                or original["eval_date"] <= d
                                or (d_index+1 < len(dates) and original["eval_date"] != dates[d_index+1])):
                            invalid = True
                        else:
                            returns.append(net_return(entry, exit_price, original["eval_date"]))
                    value = None if invalid or not returns else statistics.mean(returns)
                    cached[key] = (value, tuple(p["stock_code"] for p in chosen))
                value, codes = cached[key]
                matrix[i].append(value); sigs[i].append(codes)
                if value is None:
                    anomaly_selections[f"{budget}:{i}"] += 1
            if d_index % 80 == 0:
                print("SIM", budget, d_index, "/", len(dates), flush=True)
        policies[budget] = matrix
        signatures[budget] = len({tuple(s) for s in sigs})
        selection_examples[budget] = sigs

    train_end, val_end = int(len(dates)*0.6), int(len(dates)*0.8)
    # A full next-session observation gap before validation/test.
    splits = {"train": list(range(0,train_end-1)), "validation": list(range(train_end,val_end-1)),
              "test": list(range(val_end,len(dates)))}
    results = {}
    for budget, matrix in policies.items():
        def objective(i, indexes):
            x = [matrix[i][j] for j in indexes]
            if any(v is None for v in x):
                return -math.inf
            return sum(math.log1p(v/100) for v in x)
        distance = lambda i: sum(abs(a-b) for a,b in zip(configs[i],configs[baseline]))
        train_rank = sorted(range(len(configs)), key=lambda i:(-objective(i,splits["train"]),distance(i),i))
        shortlist = train_rank[:10]
        winner = max(shortlist, key=lambda i:(objective(i,splits["validation"]),-distance(i),-i))
        hindsight = max(range(len(configs)), key=lambda i:(objective(i,list(range(len(dates)))),-distance(i),-i))
        if not math.isfinite(objective(winner,splits["validation"])):
            raise ValueError("no fully priced validation policy")
        all_trials = [{"units":list(c), "quotas":list(allocations(c,budget)),
                       **{split:summary([matrix[i][j] for j in indexes]) for split,indexes in splits.items()}}
                      for i,c in enumerate(configs)]
        difference = [matrix[winner][j]-matrix[baseline][j] for j in splits["test"]
                      if matrix[winner][j] is not None and matrix[baseline][j] is not None]
        # Adaptive trial: only one unit transfer every 20 sessions; calibration
        # uses preceding 120+40 sessions, ending at least one full session earlier.
        current, changes, adaptive = baseline, [], []
        for j in splits["test"]:
            if (j-val_end)%20 == 0 and j >= 162:
                train = list(range(j-161,j-41)); validation=list(range(j-41,j-1))
                neighbors=[i for i,c in enumerate(configs) if sum(abs(a-b) for a,b in zip(c,configs[current]))<=2]
                eligible=[i for i in neighbors if objective(i,train)>objective(current,train)]
                candidate=max(eligible, key=lambda i:objective(i,validation),default=current)
                diffs=[matrix[candidate][k]-matrix[current][k] for k in validation
                       if matrix[candidate][k] is not None and matrix[current][k] is not None]
                ci=block_ci(diffs)
                if (candidate!=current and len(diffs)==len(validation) and ci[0] is not None and ci[0]>0
                        and summary([matrix[candidate][k] for k in validation])["close_to_open_mdd_pct"]
                        >=summary([matrix[current][k] for k in validation])["close_to_open_mdd_pct"]):
                    changes.append({"date":dates[j],"from":list(configs[current]),"to":list(configs[candidate]),
                                    "latest_calibration_date":dates[j-2]})
                    current=candidate
            adaptive.append(matrix[current][j])
        testvals = [matrix[winner][j] for j in splits["test"]]
        results[str(budget)]={"baseline":all_trials[baseline],"selected_on_train_validation":all_trials[winner],
            "hindsight_best_not_deployable":all_trials[hindsight],"unique_pick_sequences":signatures[budget],
            "test_paired_improvement_ci95_pct":block_ci(difference),
            "extra_cost_test":{str(c):summary([None if v is None else v-c for v in testvals]) for c in (0,0.1,0.3,0.5)},
            "adaptive_test":summary(adaptive),"adaptive_changes":changes,"trials":all_trials,
            "selected_test_picks":[{"date":dates[j],"codes":selection_examples[budget][winner][j],
                                    "net_return_pct":matrix[winner][j]} for j in splits["test"]]}
    report={"status":"RESEARCH_ONLY_NOT_APPROVED_FOR_PRODUCTION", "metadata":metadata,
            "refill_policy":refill,
            "rows":len(rows),"days":len(dates),"from":dates[0],"to":dates[-1],
            "source_order":SOURCES,"trials_per_budget":len(configs),"total_trials":len(configs)*2,
            "splits":{k:{"count":len(v),"from":dates[v[0]],"to":dates[v[-1]]} for k,v in splits.items()},
            "source_code_hashes":{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in (ROOT/'research/v3_walkforward.py', ROOT/'stock/v3_scoring.py',
                                            ROOT/'stock/theme_diversify.py', ROOT/'stock/v3_engine.py')},
            "anomaly_selections_by_policy":dict(anomaly_selections),"results":results,
            "limitations":["fixed survivor-biased universe; not historical whole market",
                "no historical theme / ka10023 / ka10024 lists; five sources only",
                "fully known close used as both signal and execution; optimistic non-executable timing",
                "KRX daily close to next open, NOT 19:50 after-market entry or NXT 08:00 exit",
                "existing V3 scorer held fixed, not reproduction of production V2",
                "daily close*volume proxy, no orderbook, market impact, corporate-action audit",
                "previously researched calendar dates are not virgin unseen data",
                "MDD based on daily round-trip equity, not intraday maximum loss",
                "equal capital allocation, fractional shares, daily reinvestment; actual cash settlement not simulated",
                "standard commissions not historical account promotions; no theme diversification possible"]}
    name = 'capped_control' if original_only else 'simulation'
    write_json(OUT/(name+('' if refill else '_no_refill')+'.json'),report)
    print(json.dumps({k:v for k,v in report.items() if k not in ('results','limitations','anomaly_selections_by_policy')},ensure_ascii=False),flush=True)
    for budget,result in results.items():
        print('RESULT',budget,json.dumps({k:v for k,v in result.items() if k not in ('trials','selected_test_picks')},ensure_ascii=False),flush=True)
    return report


def study_pool(day: list[dict], kind: str, direction: str, limit: int | None, h: dict) -> list[dict]:
    """Direction filter precedes ranking and cap. No future outcomes accepted."""
    day=[r for r in day if direction=='all'
         or (direction=='up' and r['stock_diff']>0)
         or (direction=='down' and r['stock_diff']<0)
         or (direction=='flat' and r['stock_diff']==0)]
    if kind in SOURCES:
        candidates=h['_rank_source']([r for r in day if kind in r['candidate_sources']],kind)
    else:
        field='increase' if kind=='surge_amount' else 'multiple' if kind=='surge_ratio' else kind
        eligibility='multiple' if kind.startswith('surge_') else kind
        candidates=[r for r in day if r['_volume'].get('volume',0)>=5000
                    and r['_volume'].get(eligibility,0)>1]
        candidates.sort(key=lambda r:(-r['_volume'][field],-r['trading_value'],r['stock_code']))
    return candidates if limit is None else candidates[:limit]


def complete_mean(values: list, empty=None):
    """Cash/no candidates and unknown outcomes must remain distinguishable."""
    if not values:
        return empty
    return None if any(v is None or not math.isfinite(v) for v in values) else statistics.mean(values)


def source_study() -> dict:
    """Compare sources separately; fixed scores, no policy fitting or promotion."""
    h=helpers(); rows,metadata=load_rows(h)
    bars=json.loads((OUT/'public_daily_candles.json').read_text(encoding='utf-8'))['codes']
    volume=daily_volume_features(bars); by_day=defaultdict(list); originals={}
    features=('stock_code','entry_close','stock_diff','trading_value','volume_ratio20',
              'return_5d_pct','return_20d_pct','above_ma20','ma5_above_ma20','ma20_above_ma50',
              'near_high_pct','close_position_pct','rsi14','atr_pct','candidate_source','candidate_sources','prev_day_pct')
    for row in rows:
        key=(row['rec_date'],row['stock_code']); originals[key]=row
        f={k:row[k] for k in features if k in row}
        f['_volume']=volume.get(key,{})
        f['_v3_axis_scores']=h['v3_axis_scores'](f)
        f['_v3_hard_block_reasons']=h['v3_hard_block_reasons'](f)
        by_day[row['rec_date']].append(f)
    dates=sorted(by_day); n=len(dates)
    splits={'train':list(range(int(n*.6)-1)),
            'validation':list(range(int(n*.6),int(n*.8)-1)),
            'test':list(range(int(n*.8),n)), 'all':list(range(n))}
    returns={}
    for i,day in enumerate(dates):
        for row in by_day[day]:
            key=(day,row['stock_code']); original=originals[key]
            invalid=(original['price_gap_anomaly'] or original['next_open']<=0
                     or original['eval_date']<=day
                     or (i+1<n and original['eval_date']!=dates[i+1]))
            returns[key]=None if invalid else net_return(original['entry_close'],original['next_open'],original['eval_date'])
    results=[]
    kinds=(*SOURCES,'surge_amount','surge_ratio','record5','record20','record60')
    for kind,limit,direction in itertools.product(kinds,(30,None),('all','up','down','flat')):
        daily=[]
        for day in dates:
            pool=study_pool(by_day[day],kind,direction,limit,h)
            chosen=h['select_v3_for_day'](pool,weights=WEIGHTS,regular_threshold=75,
                max_regular_picks=2,minimum_daily_picks=1) if pool else []
            outcomes=[returns[(day,r['stock_code'])] for r in chosen]
            # A source that produces no candidates holds cash; a missing price
            # is NOT cash or zero. No replacement from a different source.
            value=complete_mean(outcomes,empty=0.0)
            candidate_returns=[returns[(day,r['stock_code'])] for r in pool]
            daily.append({'date':day,'candidate_count':len(pool),'picks':[r['stock_code'] for r in chosen],
                'return_pct':value,
                'candidate_mean_pct':complete_mean(candidate_returns),
                'hard_block_pick_count':sum(bool(r.get('v3_hard_block_reasons')) for r in chosen)})
        groups={}
        for name,indexes in splits.items():
            active=[daily[i] for i in indexes if daily[i]['picks']]
            groups[name]={'calendar':summary([daily[i]['return_pct'] for i in indexes]),
                'active':summary([r['return_pct'] for r in active]),
                'no_candidate_days':len(indexes)-len(active),
                'candidate_rows':sum(daily[i]['candidate_count'] for i in indexes),
                'hard_block_picks':sum(r['hard_block_pick_count'] for r in active),
                'candidate_mean_daily_pct':summary([daily[i]['candidate_mean_pct'] for i in indexes])['mean_pct']}
        results.append({'kind':kind,'limit':limit,'direction':direction,**groups,'daily':daily})
        if direction=='flat': print('SOURCE_STUDY',kind,limit,flush=True)
    output={'status':'DESCRIPTIVE_RESEARCH_NOT_APPROVED','metadata':metadata,
        'periods':{k:{'from':dates[ix[0]],'to':dates[ix[-1]],'days':len(ix)} for k,ix in splits.items()},
        'settings':{'weights':WEIGHTS,'threshold':75,'max_picks':2,'min_if_source_has_candidates':1,
            'empty_source':'cash zero return, never borrow another source',
            'minimum_volume':5000,'record_periods':[5,20,60],'fixed_universe':len(bars)},
        'labels':{'surge_amount':'일봉 재구성: 전일 대비 증가량',
            'surge_ratio':'일봉 재구성: 전일 대비 증가 배율',
            'record5':'일봉 재구성: 직전 5일 거래량 최대 초과',
            'record20':'일봉 재구성: 직전 20일 거래량 최대 초과',
            'record60':'일봉 재구성: 직전 60일 거래량 최대 초과'},
        'limitations':['fixed199 survivor-biased universe','known closing data and same-close execution assumption',
            'same evaluation dates previously examined','cash days mean source-only comparisons do not implement minimum daily recommendation',
            'overlapping source memberships, not causal influence ranking','missing prices excluded from summary; see missing_days',
            'daily close-to-open mark-to-market, not executable exit or intraday MDD','no MACD filter added'],
        'results':results}
    write_json(OUT/'source_study.json',output)
    print('SOURCE_STUDY_DONE',len(results),'cases',flush=True)
    return output


def pick_count_choices(pool: list[dict], h: dict, *, gap: float = 5.0) -> dict:
    """Same first pick for every policy; second eligibility uses today's data only."""
    first = h['select_v3_for_day'](pool, weights=WEIGHTS, regular_threshold=75,
        max_regular_picks=1, minimum_daily_picks=1)
    if not first:
        return {'one': [], 'two': [], 'conditional': []}
    remaining = []
    for row in pool:
        if row['stock_code'] == first[0]['stock_code']:
            continue
        score = h['score_v3_row'](row, WEIGHTS)
        if not score['hard_block_reasons']:
            remaining.append(dict(row, v3_score=score['score']))
    remaining.sort(key=lambda r: (-r['v3_score'], -r.get('trading_value', 0), r['stock_code']))
    second = remaining[:1]
    conditional = (second if second and not first[0]['v3_hard_block_reasons']
        and second[0]['v3_score'] >= 75
        and first[0]['v3_score'] - second[0]['v3_score'] <= gap else [])
    return {'one': first, 'two': first + second, 'conditional': first + conditional}


def portfolio_risk(values: list[float | None]) -> dict:
    """Full-capital daily marks, not capped at the user's target/stop prices."""
    result = summary(values)
    valid = [v for v in values if v is not None]
    streak = longest = 0
    for value in values:
        streak = streak + 1 if value is not None and value < 0 else 0
        longest = max(longest, streak)
    tail = sorted(valid)[:max(1, math.ceil(len(valid) * .05))]
    result.update(target_1_5_days=sum(v >= 1.5 for v in valid),
        target_1_5_rate_pct=100 * sum(v >= 1.5 for v in valid) / len(valid) if valid else None,
        loss_3_days=sum(v <= -3 for v in valid), loss_5_days=sum(v <= -5 for v in valid),
        loss_10_days=sum(v <= -10 for v in valid),
        worst_5_percent_mean_pct=statistics.mean(tail) if tail else None,
        longest_losing_streak=longest)
    # Missing days cannot be silently skipped in a compounded portfolio.
    if len(valid) != len(values):
        result['compound_pct'] = result['close_to_open_mdd_pct'] = None
        result['longest_losing_streak'] = None
    return result


def pick_count_study() -> dict:
    """Three allocations, frozen score/pools; no new fitting or live changes."""
    h = helpers()
    rows, metadata = load_rows(h)
    by_day = defaultdict(list)
    for row in rows:
        by_day[row['rec_date']].append(row)
    dates = sorted(by_day)
    n = len(dates)
    splits = {'train': list(range(int(n*.6)-1)),
        'validation': list(range(int(n*.6), int(n*.8)-1)),
        'test': list(range(int(n*.8), n)), 'all': list(range(n))}
    # Primary is the previously frozen five-source proposal, NOT newly fitted.
    # Equal-source pool is a sensitivity control, not a production proposal.
    scenarios = {'previous_frozen_mix': (1, 0, 0, 1, 8),
                 'equal_source_control': (2, 2, 2, 2, 2)}
    fields = ('stock_code', 'entry_close', 'stock_diff', 'trading_value', 'volume_ratio20',
        'return_5d_pct', 'return_20d_pct', 'above_ma20', 'ma5_above_ma20', 'ma20_above_ma50',
        'near_high_pct', 'close_position_pct', 'rsi14', 'atr_pct', 'candidate_source', 'candidate_sources', 'prev_day_pct')
    results = {}
    for scenario, units in scenarios.items():
        daily = []
        for i, day in enumerate(dates):
            originals = {r['stock_code']: r for r in by_day[day]}
            features = [{k: r[k] for k in fields if k in r} for r in by_day[day]]
            features.sort(key=lambda r: (-r['trading_value'], r['stock_code']))
            lookup = {r['stock_code']: j for j, r in enumerate(features)}
            pools = [[lookup[r['stock_code']] for r in h['_rank_source'](
                [r for r in features if source in r.get('candidate_sources', [])], source)]
                for source in SOURCES]
            indexes = mix(pools, allocations(units, 80), 80, refill=False)
            pool = [features[j] for j in indexes] if indexes else features[:1]
            choices = pick_count_choices(pool, h)
            # Display robustness, not a search for the best gap using test returns.
            choices['conditional_gap10'] = pick_count_choices(pool, h, gap=10)['conditional']
            choices['conditional_no_gap'] = pick_count_choices(pool, h, gap=100)['conditional']
            record = {'date': day, 'pool_count': len(pool), 'source_fallback': not bool(indexes)}
            for policy, picks in choices.items():
                evaluated = []
                for pick in picks:
                    raw = originals[pick['stock_code']]
                    valid = (not raw['price_gap_anomaly'] and raw['entry_close'] > 0
                        and raw['next_open'] > 0 and raw['eval_date'] > day
                        and (i+1 == n or raw['eval_date'] == dates[i+1]))
                    value = net_return(raw['entry_close'], raw['next_open'], raw['eval_date']) if valid else None
                    evaluated.append({'code': pick['stock_code'], 'score': pick['v3_score'],
                        'entry': raw['entry_close'], 'next_open': raw['next_open'],
                        'eval_date': raw['eval_date'], 'return_pct': value,
                        'hard_blocks': h['v3_hard_block_reasons'](pick)})
                # Each position gets half the TOTAL starting capital, including
                # its buy fees; one position receives 100%. Never add two returns.
                record[policy] = {'picks': evaluated,
                    'return_pct': complete_mean([r['return_pct'] for r in evaluated]),
                    'weights': [1 / len(evaluated)] * len(evaluated)}
            daily.append(record)
        policies = tuple(choices)
        groups = {}
        for name, ix in splits.items():
            groups[name] = {}
            for policy in policies:
                vals = [daily[j][policy]['return_pct'] for j in ix]
                groups[name][policy] = {**portfolio_risk(vals),
                    'two_pick_days': sum(len(daily[j][policy]['picks']) == 2 for j in ix),
                    'hard_block_picks': sum(bool(p['hard_blocks']) for j in ix for p in daily[j][policy]['picks']),
                    'worst_days': [{'date': daily[j]['date'], **daily[j][policy]}
                        for j in sorted(ix, key=lambda j: daily[j][policy]['return_pct']
                            if daily[j][policy]['return_pct'] is not None else math.inf)[:5]]}
            pairs = [daily[j]['two']['picks'] for j in ix if len(daily[j]['two']['picks']) == 2
                and daily[j]['two']['return_pct'] is not None]
            returns = [(p[0]['return_pct'], p[1]['return_pct']) for p in pairs]
            changes = [(b-a)/2 for a, b in returns]
            groups[name]['pair_diagnostics'] = {'days': len(pairs),
                'both_positive': sum(a > 0 and b > 0 for a, b in returns),
                'both_negative': sum(a < 0 and b < 0 for a, b in returns),
                'opposite_signs': sum(a*b < 0 for a, b in returns),
                'first_profit_erased': sum(a > 0 and (a+b)/2 <= 0 for a, b in returns),
                'second_helped_days': sum(b > a for a, b in returns),
                'second_hurt_days': sum(b < a for a, b in returns),
                'mean_pair_minus_one_pct': complete_mean(changes),
                'difference_block_ci95_pct': block_ci(changes)}
        results[scenario] = {'source_caps': list(allocations(units, 80)),
            'groups': groups, 'daily': daily,
            'cost_sensitivity_test': {str(extra): {policy: portfolio_risk([
                None if daily[j][policy]['return_pct'] is None else daily[j][policy]['return_pct'] - extra
                for j in splits['test']]) for policy in ('one', 'two', 'conditional')}
                for extra in (0.1, 0.3, 0.5)}}
    output = {'status': 'CLOSE_TO_OPEN_REFERENCE_ONLY_NOT_DEPLOYABLE', 'metadata': metadata,
        'periods': {k: {'from': dates[ix[0]], 'to': dates[ix[-1]], 'days': len(ix)} for k, ix in splits.items()},
        'settings': {'weights': WEIGHTS, 'total_capital_invested': 1.0,
            'one': '100% first ranked pick', 'two': '50/50 first and best remaining safe pick; otherwise 100% first',
            'conditional': 'second score >=75 and gap <=5, both without hard blocks; otherwise 100% first',
            'conditional_gap_status': '5 points is a provisional research condition, not approved or optimized',
            'target': 'whole-portfolio next-open net return >=1.5%, not intraday target-touch probability',
            'stop': 'no price clipping at -5%; intraday stop execution NOT simulated',
            'exit': 'next regular-session open mark only; no order book or first-20-minute rule',
            'fees': 'KRX standard buy/sell .015% each; sale tax .15% in 2025, .20% in 2026'},
        'limitations': ['fixed surviving 199-stock universe, not the historical entire market',
            'not an audit of actual operational recommendation DMs or user fills',
            'historical theme diversification unavailable and NOT claimed',
            'same final 80 days already examined; frozen primary mix was researched on this data',
            'full closing data and same-close buy assume optimistic execution',
            'no order book, liquidity/impact guarantee, settlement or integer-lot modeling',
            'opening price may be impossible to sell at, including limit-down days',
            'daily closed-trade equity drawdown, NOT intraday mark-to-market drawdown',
            'target exit, discretionary flow exit and stop execution require a separate valid intraday study'],
        'results': results}
    write_json(OUT / 'pick_count_study.json', output)
    print('PICK_COUNT_DONE', n, 'days', len(scenarios), 'fixed pools', flush=True)
    return output


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument('--fetch',action='store_true')
    parser.add_argument('--fetch-public',action='store_true')
    parser.add_argument('--original',action='store_true')
    parser.add_argument('--no-refill',action='store_true')
    parser.add_argument('--joint',action='store_true')
    parser.add_argument('--volume-proxies',action='store_true')
    parser.add_argument('--mix-units',type=int,default=10)
    parser.add_argument('--source-study',action='store_true')
    parser.add_argument('--pick-count-study',action='store_true')
    args=parser.parse_args()
    if args.pick_count_study:
        pick_count_study()
    elif args.source_study:
        source_study()
    elif args.fetch:
        fetch()
    elif args.fetch_public:
        fetch_public()
    elif args.joint:
        joint_run(args.original, not args.no_refill, proxies=args.volume_proxies, mix_units=args.mix_units)
    else:
        run(args.original, not args.no_refill)
