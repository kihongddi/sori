"""Point-in-time market-universe inputs for V3 research.

This module only prepares historical research inputs. It is not imported by the
live screener and does not alter the operational recommendation universe.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Iterable

import pandas as pd


_REQUIRED_COLUMNS = {
    "Date",
    "Code",
    "Open",
    "High",
    "Low",
    "Close",
    "Volume",
    "Marcap",
    "MarketId",
}
_PRIMARY_MARKET_IDS = {"STK", "KSQ"}


def prepare_point_in_time_inputs(
    raw_frame: pd.DataFrame,
    *,
    since: date,
    until: date,
    universe_size: int = 200,
) -> tuple[dict[str, pd.DataFrame], dict[str, set[str]], dict]:
    """Return price histories and each date's historical market-cap universe."""
    missing = sorted(_REQUIRED_COLUMNS - set(raw_frame.columns))
    if missing:
        raise ValueError(f"marcap columns missing: {', '.join(missing)}")
    if universe_size < 1:
        raise ValueError("universe_size must be positive")

    frame = raw_frame.copy()
    frame["Date"] = pd.to_datetime(frame["Date"], errors="coerce")
    frame["Code"] = frame["Code"].astype(str).str.extract(r"(\d+)", expand=False).str[-6:].str.zfill(6)
    frame = frame[frame["MarketId"].astype(str).isin(_PRIMARY_MARKET_IDS)]
    numeric_columns = ["Open", "High", "Low", "Close", "Volume", "Marcap"]
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["Date", "Code", *numeric_columns])
    frame = frame[(frame["Close"] > 0) & (frame["Marcap"] > 0)]
    frame = frame.sort_values(["Date", "Marcap"], ascending=[True, False])
    frame = frame.drop_duplicates(["Date", "Code"], keep="first")

    since_ts = pd.Timestamp(since)
    until_ts = pd.Timestamp(until)
    period = frame[(frame["Date"] >= since_ts) & (frame["Date"] <= until_ts)]
    top = period.groupby("Date", group_keys=False).head(universe_size)
    universe_codes_by_date = {
        timestamp.date().isoformat(): set(group["Code"])
        for timestamp, group in top.groupby("Date")
    }
    union_codes = set().union(*universe_codes_by_date.values()) if universe_codes_by_date else set()

    histories: dict[str, pd.DataFrame] = {}
    for code, group in frame[frame["Code"].isin(union_codes)].groupby("Code"):
        history = (
            group.sort_values("Date")
            .drop_duplicates("Date", keep="last")
            .set_index("Date")[["Open", "High", "Low", "Close", "Volume"]]
        )
        histories[str(code)] = history

    metadata = {
        "source_row_count": len(raw_frame),
        "primary_market_row_count": len(frame),
        "universe_size": universe_size,
        "universe_date_count": len(universe_codes_by_date),
        "historical_union_code_count": len(union_codes),
        "since": since.isoformat(),
        "until": until.isoformat(),
    }
    return histories, universe_codes_by_date, metadata


def load_point_in_time_parquets(
    paths: Iterable[str | Path],
    *,
    since: date,
    until: date,
    universe_size: int = 200,
) -> tuple[dict[str, pd.DataFrame], dict[str, set[str]], dict]:
    """Load yearly marcap Parquet files and prepare point-in-time inputs."""
    sources = [Path(path) for path in paths]
    if not sources:
        raise ValueError("at least one marcap parquet path is required")
    frames = [pd.read_parquet(path) for path in sources]
    histories, universes, metadata = prepare_point_in_time_inputs(
        pd.concat(frames, ignore_index=True),
        since=since,
        until=until,
        universe_size=universe_size,
    )
    metadata["source_files"] = [str(path) for path in sources]
    return histories, universes, metadata
