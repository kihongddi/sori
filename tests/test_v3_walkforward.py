from datetime import date

import pandas as pd

from research.v3_walkforward import (
    V3WalkforwardConfig,
    build_v3_candidate_rows,
    optimise_v3_policy,
    load_v3_candidate_dataset,
    select_v3_for_day,
    v3_axis_scores,
    write_v3_candidate_dataset,
)


def _history(start_price=100.0, changes=None, volumes=None):
    changes = changes or [0.2] * 30
    closes = [start_price]
    for change in changes:
        closes.append(closes[-1] * (1 + change / 100.0))
    index = pd.bdate_range("2026-01-01", periods=len(closes))
    volumes = volumes or [2_000_000] * len(closes)
    return pd.DataFrame(
        {
            "Open": [value * 0.998 for value in closes],
            "High": [value * 1.01 for value in closes],
            "Low": [value * 0.99 for value in closes],
            "Close": closes,
            "Volume": volumes,
        },
        index=index,
    )


def _candidate(code, *, score_shape="normal", gain=4.0, return_pct=1.0):
    row = {
        "rec_date": "2026-01-02",
        "eval_date": "2026-01-05",
        "stock_code": code,
        "entry_close": 100.0,
        "next_open_return_pct": return_pct,
        "price_gap_anomaly": False,
        "stock_diff": gain,
        "prev_day_pct": 1.0,
        "return_5d_pct": 3.0,
        "return_20d_pct": 7.0,
        "trading_value": 150_000_000_000,
        "volume_ratio20": 1.5,
        "above_ma20": True,
        "ma5_above_ma20": True,
        "ma20_above_ma50": True,
        "near_high_pct": 5.0,
        "close_position_pct": 70.0,
        "rsi14": 60.0,
        "atr_pct": 4.0,
        "candidate_source": "pullback",
        "candidate_sources": ["pullback"],
    }
    if score_shape == "weak":
        row.update(
            {
                "return_5d_pct": -8.0,
                "above_ma20": False,
                "ma5_above_ma20": False,
                "near_high_pct": 30.0,
                "close_position_pct": 20.0,
                "candidate_source": "momentum",
            }
        )
    return row


def test_candidate_builder_keeps_pullback_and_momentum_sources():
    large_volume = [500_000_000] * 31
    steady = _history(
        changes=[0.3] * 22 + [0.3, 0.3, 0.3, 0.3, 0.3, 0.3, -1.0, 0.1],
        volumes=large_volume,
    )
    momentum = _history(changes=[0.1] * 28 + [5.0, 0.1], volumes=large_volume)
    since = steady.index[-2].date()
    until = steady.index[-2].date()

    rows, summary = build_v3_candidate_rows(
        {"000001": steady, "000002": momentum},
        since,
        until,
        max_candidates=10,
    )

    assert summary["candidate_days"] == 1
    sources = {source for row in rows for source in row["candidate_sources"]}
    assert "pullback" in sources
    assert "momentum" in sources


def test_candidate_builder_respects_point_in_time_universe():
    large_volume = [500_000_000] * 31
    first = _history(changes=[0.2] * 28 + [5.0, 0.1], volumes=large_volume)
    second = _history(start_price=200.0, changes=[0.2] * 28 + [4.0, 0.1], volumes=large_volume)
    target = first.index[-2].date()

    rows, summary = build_v3_candidate_rows(
        {"000001": first, "000002": second},
        target,
        target,
        max_candidates=10,
        universe_codes_by_date={target.isoformat(): {"000002"}},
    )

    assert {row["stock_code"] for row in rows} == {"000002"}
    assert summary["universe_mode"] == "point_in_time_by_date"
    assert all("생존편향" not in item for item in summary["known_limitations"])


def test_entry_axis_penalises_chase_above_seven_percent():
    calm = v3_axis_scores(_candidate("000001", gain=4.0))["entry"]
    chase = v3_axis_scores(_candidate("000002", gain=12.0))["entry"]
    assert calm > chase


def test_selector_uses_one_rescue_when_regular_cut_is_not_met():
    rows = [_candidate("000001", score_shape="weak")]
    selected = select_v3_for_day(
        rows,
        weights={"trend": 20, "liquidity": 20, "entry": 20, "stability": 20, "source": 20},
        regular_threshold=99.0,
    )
    assert len(selected) == 1
    assert selected[0]["v3_tier"] == "rescue"
    assert selected[0]["v3_selection_reason"] == "최소 1종목 보강 기준 최고점"


def test_selector_does_not_use_hard_block_when_safe_reserve_exists():
    hard = _candidate("000001", gain=26.0)
    safe = _candidate("000002", score_shape="weak", gain=2.0)
    selected = select_v3_for_day(
        [hard, safe],
        weights={"trend": 20, "liquidity": 20, "entry": 20, "stability": 20, "source": 20},
        regular_threshold=99.0,
    )
    assert selected[0]["stock_code"] == "000002"
    assert selected[0]["v3_tier"] == "rescue"


def test_selector_gain_band_is_only_for_regular_tier():
    outside = _candidate("000001", gain=1.5)
    selected = select_v3_for_day(
        [outside],
        weights={"trend": 0, "liquidity": 60, "entry": 40, "stability": 0, "source": 0},
        regular_threshold=0.0,
        regular_gain_min_pct=2.0,
        regular_gain_max_pct=6.0,
    )

    assert len(selected) == 1
    assert selected[0]["v3_tier"] == "rescue"


def test_optimizer_keeps_test_period_out_of_policy_selection():
    rows = []
    days = pd.bdate_range("2026-01-01", periods=10)
    for index, timestamp in enumerate(days):
        row = _candidate(f"{index + 1:06d}", return_pct=1.0 if index < 8 else -1.0)
        row["rec_date"] = timestamp.date().isoformat()
        row["eval_date"] = (timestamp + pd.offsets.BDay(1)).date().isoformat()
        rows.append(row)
    payload = optimise_v3_policy(
        rows,
        config=V3WalkforwardConfig(
            weight_step=50,
            regular_thresholds=(60.0, 90.0),
            validation_shortlist=6,
        ),
    )
    assert payload["search"]["test_used_for_policy_selection"] is False
    assert payload["chosen_policy"]["regular_threshold"] == 90.0
    assert payload["split_day_counts"] == {"train": 6, "validation": 2, "test": 2}
    assert payload["test"]["daily_stats"]["avg_pct"] == -1.2277


def test_candidate_dataset_round_trip(tmp_path):
    path = write_v3_candidate_dataset([_candidate("000001")], {"candidate_days": 1}, tmp_path / "v3.json")
    rows, metadata = load_v3_candidate_dataset(path)
    assert rows[0]["stock_code"] == "000001"
    assert metadata["candidate_days"] == 1
    assert metadata["candidate_source_counts"] == {"pullback": 1}
    assert metadata["price_gap_anomaly_count"] == 0
