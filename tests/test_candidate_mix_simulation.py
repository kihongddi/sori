"""Offline research invariants: no service or original data access."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "candidate_mix", Path(__file__).resolve().parents[1] / "research/candidate_mix_simulation.py")
sim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sim)


def test_allocations_preserve_budget():
    for budget in (1, 45, 80):
        for units in ((2, 2, 2, 2, 2), (6, 1, 1, 1, 1), (0, 0, 0, 0, 10)):
            quotas = sim.allocations(units, budget)
            assert sum(quotas) == budget
            assert all(q >= 0 for q in quotas)
            assert all(q == 0 for u, q in zip(units, quotas) if not u)


def test_source_grid_allows_gradual_moves_from_concentrated_policy():
    grid=sim.source_grid()
    assert len(grid)==1001
    assert len(set(grid))==1001
    assert (0,0,0,10,0) in grid
    assert (0,0,0,9,1) in grid
    assert all(sum(u)==10 and min(u)>=0 for u in grid)


@pytest.mark.parametrize('bad', [
    [-10,30,-1,5,999],  # Higher profit but worse training drawdown.
    [-1,5,-10,30,999],  # Higher profit but worse validation drawdown.
    [-1,5,float('nan'),30,999],
])
def test_policy_rejects_worse_drawdown_or_missing_prices(bad):
    values={0:[-1,2,-1,2,0],1:bad}
    assert sim.choose_policy([1],0,values.__getitem__,[0,1],[2,3])==0


def test_policy_accepts_equal_drawdown_profit_gain_without_using_future():
    values={0:[-1,2,-1,2,999],1:[-1,3,-1,3,-99]}
    assert sim.choose_policy([0,1],0,values.__getitem__,[0,1],[2,3])==1
    values[1][-1]=float('nan')
    assert sim.choose_policy([0,1],0,values.__getitem__,[0,1],[2,3])==1


def test_policy_keeps_current_on_tie_or_invalid_reference():
    values={0:[-1,2,-1,2],1:[-1,2,-1,2]}
    assert sim.choose_policy([1],0,values.__getitem__,[0,1],[2,3])==0
    values[0][0]=float('nan')
    assert sim.choose_policy([1],0,values.__getitem__,[0,1],[2,3])==0


def test_seven_sources_share_budget_and_match_five_source_control():
    assert len(sim.source_grid(7,5))==462
    assert len(sim.source_grid(5,5))==126
    quotas=sim.allocations((1,1,1,0,0,1,1),80)
    assert quotas==(16,16,16,0,0,16,16)
    assert sim.mix([[i] for i in range(7)],(1,)*7,7,refill=False)==list(range(7))
    assert sim.mix([[i] for i in range(7)],(1,)*5+(0,0),5)==list(range(5))


def test_volume_proxies_only_use_past_and_do_not_mutate_rows():
    bars=[{'date':f'2025-01-{i:02d}','Volume':v} for i,v in enumerate([6000]*5+[12000,999999],1)]
    row={'rec_date':'2025-01-06','stock_code':'000001','trading_value':1e10,
         'candidate_source':'broad_fallback','candidate_sources':[]}
    first,meta=sim.volume_proxies([row],{'000001':bars})
    assert first[0]['candidate_sources']==['volume_surge_proxy','volume_record_proxy']
    assert first[0]['_volume_delta']==6000
    assert first[0]['_record_ratio']==2
    assert row['candidate_sources']==[]
    assert meta['new_only_rows']==1
    bars[-1]['Volume']=1
    second,_=sim.volume_proxies([row],{'000001':bars})
    assert first==second


@pytest.mark.parametrize('volumes', [[6000]*6,[1000]*5+[4999],[0]*5+[10000]])
def test_volume_proxy_ties_low_volume_or_no_reference_excluded(volumes):
    bars=[{'date':str(i),'Volume':v} for i,v in enumerate(volumes)]
    row={'rec_date':'5','stock_code':'000001','trading_value':1e10,'candidate_sources':[]}
    result,_=sim.volume_proxies([row],{'000001':bars})
    assert result[0]['candidate_sources']==[]


def test_volume_proxies_need_five_previous_bars_and_limit_to_30():
    bars={str(i):[{'date':str(d),'Volume':6000 if d<5 else 12000+i} for d in range(6)] for i in range(31)}
    rows=[{'rec_date':'5','stock_code':str(i),'trading_value':1e10,'candidate_sources':[]} for i in range(31)]
    result,meta=sim.volume_proxies(rows,bars)
    assert meta['counts']=={'volume_surge_proxy':30,'volume_record_proxy':30}
    assert result[0]['candidate_sources']==[]
    early=dict(rows[0],rec_date='4')
    bars['0'][4]['Volume']=20000
    result,_=sim.volume_proxies([early],bars)
    assert result[0]['candidate_sources']==['volume_surge_proxy']


def test_record_windows_need_exact_past_window_and_ignore_future():
    bars=[{'date':f'{i:03d}','Volume':6000 if i<60 else 12000} for i in range(62)]
    f=sim.daily_volume_features({'X':bars})
    assert f[('059','X')]['record60']==0
    assert f[('060','X')]['record60']==2
    assert f[('060','X')]['record20']==2
    assert f[('060','X')]['record5']==2
    bars[-1]['Volume']=1e12
    changed=sim.daily_volume_features({'X':bars})
    assert f[('060','X')]==changed[('060','X')]


def test_study_rank_direction_and_cap_are_independent():
    day=[{'stock_code':'A','stock_diff':1,'trading_value':100,
          '_volume':{'volume':20000,'increase':10000,'multiple':2}},
         {'stock_code':'B','stock_diff':-1,'trading_value':200,
          '_volume':{'volume':6000,'increase':5000,'multiple':6}},
         {'stock_code':'C','stock_diff':0,'trading_value':300,
          '_volume':{'volume':5500,'increase':4500,'multiple':5.5}}]
    assert sim.study_pool(day,'surge_amount','all',1,{})[0]['stock_code']=='A'
    assert sim.study_pool(day,'surge_ratio','all',1,{})[0]['stock_code']=='B'
    assert sim.study_pool(day,'surge_ratio','up',1,{})[0]['stock_code']=='A'
    assert sim.study_pool(day,'surge_ratio','flat',None,{})[0]['stock_code']=='C'
    assert len(sim.study_pool(day,'surge_ratio','all',None,{}))==3
    assert len(day)==3


@pytest.mark.parametrize('values,expected', [([],0.0),([1,3],2),([1,None],None),([float('nan')],None)])
def test_source_study_cash_is_not_missing(values,expected):
    assert sim.complete_mean(values,empty=0.0)==expected


def test_fifth_source_gets_space_and_duplicates_do_not_consume_slots():
    pools = [[0, 1, 2], [0, 3, 4], [0, 5], [0, 6], [0, 7, 8]]
    chosen = sim.mix(pools, (1, 1, 1, 1, 1), 5)
    assert chosen == [0, 3, 5, 6, 7]
    assert len(chosen) == len(set(chosen))


def test_shortage_refills_enabled_sources_only():
    assert sim.mix([[0], [], [], [], [1, 2, 3]], (1, 1, 1, 1, 1), 5) == [0, 1, 2, 3]
    assert sim.mix([[0], [], [], [], [1, 2, 3]], (5, 0, 0, 0, 0), 5) == [0]


def test_no_refill_respects_source_caps():
    pools = [[0,1,2,3], [], [], [], [4]]
    assert sim.mix(pools, (1,1,1,1,1), 5, refill=False) == [0,4]
    assert sim.mix(pools, (1,1,1,1,1), 5) == [0,4,1,2,3]


def test_costs_apply_both_sides_and_sell_date_tax():
    assert sim.net_return(100, 100, "2025-12-31") == pytest.approx(-0.179973004)
    assert sim.net_return(100, 100, "2026-01-02") == pytest.approx(-0.229965505)
    assert sim.net_return(100, 100, "2026-01-02", 0.3) == pytest.approx(-0.529965505)


def test_drawdown_counts_initial_capital_and_missing_not_zero():
    result = sim.summary([-10, None, 5])
    assert result["close_to_open_mdd_pct"] == pytest.approx(-10)
    assert result["compound_pct"] == pytest.approx(-5.5)
    assert result["missing_days"] == 1
    assert result["mean_pct"] == -2.5


def test_outcome_columns_do_not_change_scores_or_selection():
    h = sim.helpers()
    rows = [{"stock_code":str(i),"entry_close":100,"trading_value":2e11,
             "stock_diff":3+i,"rsi14":60,"volume_ratio20":2,"near_high_pct":4,
             "candidate_source":"leader"} for i in range(3)]
    kwargs = dict(weights=sim.WEIGHTS, regular_threshold=75, max_regular_picks=2, minimum_daily_picks=1)
    first = h["select_v3_for_day"](rows, **kwargs)
    changed = [dict(r, next_open=100000*(i+1), next_open_return_pct=9999-i,
                    eval_date="2099-01-01", price_gap_anomaly=True) for i,r in enumerate(rows)]
    second = h["select_v3_for_day"](changed, **kwargs)
    assert [r["stock_code"] for r in first] == [r["stock_code"] for r in second]
    assert [r["v3_score"] for r in first] == [r["v3_score"] for r in second]


def test_constant_block_difference_ci():
    assert sim.block_ci([0.2]*40) == pytest.approx([0.2,0.2])


def test_vectorized_picker_matches_existing_picker():
    h=sim.helpers(); rng=sim.np.random.default_rng(777)
    for _ in range(30):
        rows=[]
        for i in range(12):
            rows.append({'stock_code':str(i),'entry_close':100,'trading_value':float(rng.uniform(1e9,3e11)),
                         'stock_diff':float(rng.uniform(-5,29)),'rsi14':float(rng.uniform(30,99)),
                         'volume_ratio20':float(rng.uniform(0,4)),'near_high_pct':float(rng.uniform(0,15)),
                         'atr_pct':float(rng.uniform(1,20)),'candidate_source':'leader'})
        rows.sort(key=lambda r:-r['trading_value'])
        scores=[]; safe=[]; risks=[]
        for r in rows:
            result=h['score_v3_row'](r,sim.WEIGHTS)
            scores.append(result['score']); safe.append(not result['hard_block_reasons'])
            risks.append(h['_emergency_risk_rank']({'v3_hard_block_reasons':result['hard_block_reasons']})[0])
        mask=rng.random(12)>.3
        mask[0]=True
        mask &= sim.np.array([r['stock_diff'] < sim.V3_MAX_DAILY_GAIN for r in rows])
        for count in (1,2):
            chosen=h['select_v3_for_day']([r for r,yes in zip(rows,mask) if yes],weights=sim.WEIGHTS,
                regular_threshold=75,max_regular_picks=count,minimum_daily_picks=1)
            first,second=sim.select_array(sim.np.array([scores]),sim.np.array([safe]),sim.np.array([risks]),
                                         mask[None,:],75,count)
            indexes=([first[0]] if first[0]>=0 else [])+([second[0]] if second[0]>=0 else [])
            assert [rows[i]['stock_code'] for i in indexes]==[r['stock_code'] for r in chosen]


def test_vectorized_picker_keeps_empty_eligible_pool_empty():
    values = sim.np.array([[95.0, 90.0]])
    eligible = sim.np.array([[False, False]])
    first, second = sim.select_array(values, eligible, sim.np.zeros_like(values), eligible, 75, 2)
    assert first.tolist() == [-1]
    assert second.tolist() == [-1]


def test_shared_selector_keeps_cached_blocks_from_bypassing_daily_gain_limit():
    rows = [dict(count_row("A", 95), stock_diff=15)]
    helpers = sim.helpers()
    assert helpers["score_v3_row"](rows[0], sim.WEIGHTS)["hard_block_reasons"]
    assert helpers["select_v3_for_day"](
        rows, weights=sim.WEIGHTS, regular_threshold=99, max_regular_picks=2, minimum_daily_picks=1
    ) == []


def test_shared_selector_treats_old_ma5_block_as_a_warning():
    row = dict(count_row("A", 95), _v3_hard_block_reasons=["종가 < MA5(10,100)"])
    selected = sim.helpers()["select_v3_for_day"](
        [row], weights=sim.WEIGHTS, regular_threshold=75, max_regular_picks=2, minimum_daily_picks=1
    )
    assert selected[0]["v3_tier"] == "regular"
    assert selected[0]["v3_hard_block_reasons"] == []


def count_row(code, score, *, blocked=False):
    return {'stock_code': code, 'entry_close': 100, 'trading_value': 2e11,
        'stock_diff': 0, 'rsi14': 60, 'volume_ratio20': 2, 'atr_pct': 3,
        '_v3_axis_scores': {axis: score for axis in sim.WEIGHTS},
        '_v3_hard_block_reasons': ['極端 risk'] if blocked else []}


@pytest.mark.parametrize('score,expected', [(82, 2), (80, 2), (79, 1), (74, 1)])
def test_count_conditional_preserves_first_and_checks_quality(score, expected):
    rows = [count_row('A', 85), count_row('B', score)]
    selected = sim.pick_count_choices(rows, sim.helpers())
    assert [r['stock_code'] for r in selected['one']] == ['A']
    assert [r['stock_code'] for r in selected['two']] == ['A', 'B']
    assert len(selected['conditional']) == expected
    assert all(rs[0]['stock_code'] == 'A' for rs in selected.values())


def test_count_second_never_forces_a_hard_block_or_duplicate():
    selected = sim.pick_count_choices([count_row('A', 85), count_row('A', 85),
        count_row('B', 95, blocked=True)], sim.helpers())
    assert all([r['stock_code'] for r in rs] == ['A'] for rs in selected.values())
    assert sim.pick_count_choices([], sim.helpers()) == {'one': [], 'two': [], 'conditional': []}


def test_count_future_outcomes_cannot_change_allocation():
    rows = [count_row('A', 85), count_row('B', 82)]
    before = sim.pick_count_choices(rows, sim.helpers())
    for row in rows:
        row.update(next_open=-9999, next_open_return_pct=999, eval_date='2099-01-01')
    after = sim.pick_count_choices(rows, sim.helpers())
    assert {k: [r['stock_code'] for r in rs] for k, rs in before.items()} == {
        k: [r['stock_code'] for r in rs] for k, rs in after.items()}


def test_count_return_uses_total_capital_and_never_clips_losses():
    assert sim.complete_mean([3, -3]) == 0
    assert sim.complete_mean([-30, 2]) == -14
    result = sim.portfolio_risk([3, -14, -5, -1, 1.5])
    assert result['target_1_5_days'] == 2
    assert result['target_1_5_rate_pct'] == 40
    assert result['loss_5_days'] == 2
    assert result['loss_10_days'] == 1
    assert result['worst_day_pct'] == -14
    assert result['worst_5_percent_mean_pct'] == -14
    assert result['longest_losing_streak'] == 3
    assert result['close_to_open_mdd_pct'] < -14


def test_count_missing_position_is_not_cash_or_half_capital():
    assert sim.complete_mean([3, None]) is None
    result = sim.portfolio_risk([3, None, -1])
    assert result['missing_days'] == 1
    assert result['compound_pct'] is None
    assert result['close_to_open_mdd_pct'] is None
    assert result['longest_losing_streak'] is None


def test_count_study_runs_every_source_and_keeps_missing_outcomes(monkeypatch, tmp_path):
    from datetime import date, timedelta
    rows = []
    for i in range(10):
        for code, gain in [('A', 2), ('B', 3)]:
            rows.append(dict(count_row(code, 85), rec_date=(date(2025, 1, 1)+timedelta(days=i)).isoformat(),
                eval_date=(date(2025, 1, 2)+timedelta(days=i)).isoformat(), stock_diff=gain,
                prev_day_pct=5, near_high_pct=4, candidate_source='leader',
                candidate_sources=list(sim.SOURCES), next_open=103,
                price_gap_anomaly=False))
    monkeypatch.setattr(sim, 'load_rows', lambda h: (rows, {'synthetic': True}))
    monkeypatch.setattr(sim, 'OUT', tmp_path)
    first = sim.pick_count_study()
    assert (tmp_path / 'pick_count_study.json').exists()
    # Alter ALL future labels on the last day. The same picks/weights must stay,
    # with missing outcome, never a replacement winner or a zero return.
    for row in rows[-2:]:
        row['next_open'] = 0
    second = sim.pick_count_study()
    for scenario in first['results']:
        a = first['results'][scenario]['daily'][-1]
        b = second['results'][scenario]['daily'][-1]
        for policy in ['one', 'two', 'conditional']:
            assert [p['code'] for p in a[policy]['picks']] == [p['code'] for p in b[policy]['picks']]
            assert a[policy]['weights'] == b[policy]['weights']
            assert sum(b[policy]['weights']) == pytest.approx(1)
            assert b[policy]['return_pct'] is None
            stats = second['results'][scenario]['groups']['test'][policy]
            assert stats['missing_days'] == 1
            assert stats['compound_pct'] is None


def test_score_study_keeps_future_outcomes_out_of_selection(monkeypatch, tmp_path):
    from copy import deepcopy
    from datetime import date, timedelta
    from research import risk_filter_study as study

    days, outcomes, next_day = {}, {}, {}
    for i in range(9):
        day = (date(2026, 8, 11) + timedelta(days=i)).isoformat()
        next_day[day] = (date(2026, 8, 12) + timedelta(days=i)).isoformat()
        days[day] = [dict(count_row(code, 85), stock_diff=gain, near_high_pct=4,
                          return_5d_pct=5, return_20d_pct=10, above_ma20=True,
                          ma5_above_ma20=True, ma20_above_ma50=True,
                          close_position_pct=70, candidate_source='leader')
                     for code, gain in [('A', 3), ('B', 1)]]
        outcomes.update({day + '|' + row['stock_code']: {'next_open': 103}
                         for row in days[day]})
    data = dict(days=days, outcomes=outcomes, next_day=next_day,
                fingerprint='synthetic', universe=2)
    monkeypatch.setattr(study, 'OUTPUT', tmp_path)
    monkeypatch.setattr(study, 'emit', lambda *a, **kw: None)
    first = study.score_study(deepcopy(data))
    assert first['approved_policy']['case'] == 't20_l0_e80_s0_two'
    assert first['approved_policy']['weights'] == study.V3_DEFAULT_WEIGHTS
    assert first['results'][first['approved_policy']['case']]['weights'] == study.V3_DEFAULT_WEIGHTS
    later = first['chronological_trial']['later_dates']
    for key in outcomes:
        if key.split('|')[0] in later:
            outcomes[key] = None
    second = study.score_study(deepcopy(data))
    assert len(first['results']) == 392
    assert set(first['chronological_trial']['train_dates']).isdisjoint(later)
    assert set(first['chronological_trial']['validation_dates']).isdisjoint(later)
    for name, original in first['daily'].items():
        changed = second['daily'][name]
        assert sum(first['results'][name]['weights'].values()) == 100
        for day in days:
            assert changed[day]['codes'] == original[day]['codes']
            assert changed[day]['scores'] == original[day]['scores']
        assert changed[later[-1]]['codes']
        assert changed[later[-1]]['net_pct'] is None
        assert second['results'][name]['total']['missing_days'] == len(later)
        assert second['results'][name]['total']['compound_pct'] is None
        assert second['results'][name]['total']['close_to_open_mdd_pct'] is None
    for trial, original in first['chronological_trial']['trials'].items():
        assert second['chronological_trial']['trials'][trial]['chosen'] == original['chosen']


def minute_item(stamp, volume=100, cumulative=100, **extra):
    return dict(cntr_tm=stamp, open_pric='100', high_pric='104', low_pric='98',
                cur_prc='102', trde_qty=str(volume), acc_trde_qty=str(cumulative), **extra)


def test_minute_snapshot_excludes_unfinished_and_later_bars():
    from research import risk_filter_study as study

    items = [minute_item('20260811194000', 900, 1200), minute_item('20260811193000', 200, 300),
             minute_item('20260811080000')]
    rows = study.minute_page(dict(return_code=0, stk_cd='005930', stk_min_pole_chart_qry=items),
                             '005930', '2026-11-04')
    bar = study.cutoff_bar(rows, '20260811')
    assert bar['Volume'] == 300 and bar['Close'] == 102
    assert 'Value' not in bar  # Missing exact turnover must not become a price-times-volume proxy.
    assert bar['last_bar_start'] == '20260811193000'
    rows[0][1:7] = [1000, 100000, 900, 99999, 999999, 1000299]
    assert study.cutoff_bar(rows, '20260811') == bar
    assert study.cutoff_bar(rows, '20260812') is None
    rows[-1][5] = 99
    with pytest.raises(ValueError, match='cumulative_volume'):
        study.cutoff_bar(rows, '20260811')


@pytest.mark.parametrize('changes', [
    {'high_pric': 'NaN'}, {'trde_qty': '-1'}, {'acc_trde_qty': '1.5'},
    {'low_pric': '110'}, {'cntr_tm': '20271104193000'},
])
def test_minute_response_rejects_invalid_data(changes):
    from research import risk_filter_study as study

    item = minute_item('20260811193000')
    item.update(changes)
    with pytest.raises(ValueError):
        study.minute_page(dict(return_code=0, stk_min_pole_chart_qry=[item]), '005930', '2026-11-04')


def test_minute_response_distinguishes_an_empty_placeholder_from_partial_data():
    from research import risk_filter_study as study

    empty = {key: '' for key in ('cntr_tm', 'open_pric', 'high_pric', 'low_pric',
                                'cur_prc', 'trde_qty', 'acc_trde_qty')}
    reply = dict(return_code=0, stk_min_pole_chart_qry=[empty])
    assert study.minute_page(reply, '005930', '2026-11-04') == []
    empty['cntr_tm'] = '20260811193000'
    with pytest.raises(ValueError):
        study.minute_page(reply, '005930', '2026-11-04')


@pytest.mark.parametrize('stalled', [False, True])
def test_minute_collector_paginates_resumes_and_never_caches_incomplete_history(monkeypatch, tmp_path, stalled):
    import gzip
    import json
    from research import risk_filter_study as study
    from stock import kiwoom_api as kw

    dates = sim.pd.bdate_range('2026-07-01', periods=36).strftime('%Y-%m-%d').tolist()
    payload = dict(version=2, market_scope='KRX+NXT', include_as_of=False, as_of=dates[-1],
                   stocks={'00088K': {'dates': dates}})
    source = tmp_path / 'input.json'
    source.write_text(json.dumps(payload), encoding='utf-8')
    monkeypatch.setattr(study, 'INPUT', source)
    monkeypatch.setattr(study, 'OUTPUT', tmp_path)
    monkeypatch.setattr(study, 'emit', lambda *a, **kw: None)
    calls = []
    def fetch(api, path, body, **continuation):
        calls.append(continuation)
        assert api == 'ka10080' and body['stk_cd'] == '00088K_AL'
        assert body['tic_scope'] == '10' and body['upd_stkpc_tp'] == '1'
        first = minute_item(dates[-1].replace('-', '')+'193000')
        older = minute_item(dates[-3].replace('-', '')+'193000')
        return dict(return_code=0, stk_cd='00088K', **{'cont-yn': 'Y', 'next-key': 'cursor'},
                    stk_min_pole_chart_qry=[first] if len(calls) == 1 or stalled else [older])
    monkeypatch.setattr(kw, '_call', fetch)
    result = study.collect_minutes()
    path = tmp_path / 'minutes/00088K.json.gz'
    assert len(calls) == 2 and calls[1] == {'cont_yn': 'Y', 'next_key': 'cursor'}
    if stalled:
        assert result['counts']['failed'] == 1 and not path.exists()
    else:
        assert result['counts']['fetched'] == 1
        with gzip.open(path, 'rt', encoding='utf-8') as saved:
            cached = json.load(saved)
        assert len(cached['rows']) == 1 and cached['meta']['market_scope'] == 'KRX+NXT'
        monkeypatch.setattr(kw, '_call', lambda *a, **kw: pytest.fail('cache reuse must not call API'))
        assert study.collect_minutes()['counts']['reused'] == 1


@pytest.mark.parametrize('price,status', [(102, 'matched'), (101, 'mismatch')])
def test_minute_price_check_ignores_future_preserves_differences_and_reuses_results(monkeypatch, tmp_path, price, status):
    import gzip
    import hashlib
    import json
    from research import risk_filter_study as study
    from stock import toss_api as toss

    dates = sim.pd.bdate_range('2026-07-01', periods=36).strftime('%Y-%m-%d').tolist()
    day = dates[-2]
    source = tmp_path / 'input.json'
    source.write_text(json.dumps(dict(stocks={'00088K': {'dates': dates}})), encoding='utf-8')
    meta = dict(stock_code='00088K', market_scope='KRX+NXT', adjusted=True, adjustment_as_of=dates[-1],
                input_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    path = tmp_path / 'minutes/00088K.json.gz'
    path.parent.mkdir()
    with gzip.open(path, 'wt', encoding='utf-8') as saved:
        json.dump(dict(meta=meta, rows=[[day.replace('-', '')+'193000', 100, 104, 98, 102, 100, 100]]), saved)
    monkeypatch.setattr(study, 'INPUT', source)
    monkeypatch.setattr(study, 'OUTPUT', tmp_path)
    monkeypatch.setattr(study, 'emit', lambda *a, **kw: None)
    def fetch(code, **kwargs):
        assert code == '00088K' and kwargs['adjusted'] is True
        assert kwargs['before'].isoformat() == day+'T19:40:00+09:00'
        return [dict(time=day+'T19:41:00+09:00', close=999999, volume=500),
                dict(time=day+'T19:40:00+09:00', close=price, volume=0)]
    monkeypatch.setattr(toss, 'get_candle_rows', fetch)
    checked = study.check_minute_prices()['checks']['00088K']
    assert checked['status'] == status
    assert checked['kiwoom_price'] == 102 and checked['toss_price'] == price
    monkeypatch.setattr(toss, 'get_candle_rows', lambda *a, **kw: pytest.fail('saved check must be reused'))
    assert study.check_minute_prices()['checks']['00088K'] == checked
