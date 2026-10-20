from datetime import date

import pandas as pd
import pytest

from research.v3_point_in_time import prepare_point_in_time_inputs


def _row(day, code, marcap, *, market_id="STK", close=100.0):
    return {
        "Date": day,
        "Code": code,
        "Open": close,
        "High": close + 1,
        "Low": close - 1,
        "Close": close,
        "Volume": 1_000,
        "Marcap": marcap,
        "MarketId": market_id,
    }


def test_point_in_time_universe_changes_by_historical_rank():
    frame = pd.DataFrame(
        [
            _row("2026-01-02", "1", 300),
            _row("2026-01-02", "2", 200),
            _row("2026-01-02", "3", 100),
            _row("2026-01-05", "1", 100),
            _row("2026-01-05", "2", 200),
            _row("2026-01-05", "3", 300),
            _row("2026-01-05", "9", 999, market_id="KNX"),
        ]
    )

    histories, universes, metadata = prepare_point_in_time_inputs(
        frame,
        since=date(2026, 1, 2),
        until=date(2026, 1, 5),
        universe_size=2,
    )

    assert universes["2026-01-02"] == {"000001", "000002"}
    assert universes["2026-01-05"] == {"000002", "000003"}
    assert set(histories) == {"000001", "000002", "000003"}
    assert metadata["historical_union_code_count"] == 3
    assert metadata["universe_date_count"] == 2


def test_point_in_time_input_rejects_missing_columns():
    with pytest.raises(ValueError, match="Marcap"):
        prepare_point_in_time_inputs(
            pd.DataFrame({"Date": ["2026-01-02"]}),
            since=date(2026, 1, 2),
            until=date(2026, 1, 2),
        )
