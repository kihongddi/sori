from __future__ import annotations

import logging
from datetime import date
from typing import Any

import requests

from stock.data import _norm_stk_cd, get_ohlcv_as_of

logger = logging.getLogger("sori.stock.strict_intraday")


class StrictIntradayUnavailable(RuntimeError):
    """Raised when a trading-day T+1 window cannot be built from intraday bars."""


def _extract_date_hhmm(value: Any) -> tuple[str | None, int | None]:
    s = str(value or "").strip()
    if len(s) >= 12 and s[:12].isdigit():
        return s[:8], int(s[8:10]) * 100 + int(s[10:12])
    if len(s) >= 4 and s[:4].isdigit():
        return None, int(s[:2]) * 100 + int(s[2:4])
    return None, None


def _as_float(value: Any) -> float:
    try:
        return float(str(value).replace(",", "").replace("+", "").strip())
    except Exception:
        return 0.0


def parse_intraday_window_rows(
    rows: list[dict],
    *,
    base_dt: str,
    source_note: str,
) -> dict | None:
    """Build the 09:00~10:00 window from normalized OHLC rows."""
    candles: list[tuple[int, float, float, float, float, float]] = []
    for item in rows or []:
        d_yyyymmdd, hhmm = _extract_date_hhmm(item.get("time"))
        if hhmm is None:
            continue
        if d_yyyymmdd and d_yyyymmdd != base_dt:
            continue
        if hhmm < 900 or hhmm > 1000:
            continue
        o = _as_float(item.get("open"))
        h = _as_float(item.get("high"))
        l = _as_float(item.get("low"))
        c = _as_float(item.get("close"))
        v = _as_float(item.get("volume"))
        if o <= 0 or h <= 0 or l <= 0 or c <= 0:
            continue
        candles.append((hhmm, o, h, l, c, v))

    if not candles:
        return None

    candles.sort(key=lambda x: x[0])
    start_candle = next((x for x in candles if x[0] >= 900), candles[0])
    high_candle = max(candles, key=lambda x: x[2])
    low_candle = min(candles, key=lambda x: x[3])
    close_candle = candles[-1]
    high_hh, high_mm = divmod(high_candle[0], 100)
    low_hh, low_mm = divmod(low_candle[0], 100)
    close_hh, close_mm = divmod(close_candle[0], 100)
    return {
        "source_note": source_note,
        "base_dt": base_dt,
        "candles_count": len(candles),
        "start_price": start_candle[1],
        "window_high": high_candle[2],
        "window_low": low_candle[3],
        "window_close": close_candle[4],
        "window_volume": sum(x[5] for x in candles),
        "high_hh": high_hh,
        "high_mm": high_mm,
        "low_hh": low_hh,
        "low_mm": low_mm,
        "close_hh": close_hh,
        "close_mm": close_mm,
    }


def _fetch_kiwoom_window(stock_code: str, eval_date: date) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    try:
        from stock import kiwoom_api as kw
    except Exception as e:
        return None, [f"kiwoom_import:{e}"]
    if not kw.is_configured():
        return None, ["kiwoom_not_configured"]

    base_dt = eval_date.strftime("%Y%m%d")
    for unit in ("1", "60"):
        try:
            if hasattr(kw, "get_minute_chart_page"):
                rows, _cont, _next = kw.get_minute_chart_page(stock_code, min_unit=unit, base_dt=base_dt)
            else:
                rows = kw.get_minute_chart(stock_code, min_unit=unit, base_dt=base_dt)
        except Exception as e:
            msg = f"kiwoom_{unit}min:{type(e).__name__}:{e}"
            errors.append(msg)
            logger.info("strict intraday Kiwoom failed (%s, %s): %s", stock_code, unit, e)
            continue

        parsed = parse_intraday_window_rows(
            rows,
            base_dt=base_dt,
            source_note="kiwoom_1min" if unit == "1" else "kiwoom_60min",
        )
        if parsed:
            parsed["source"] = "kiwoom"
            parsed["unit"] = unit
            return parsed, errors
        errors.append(f"kiwoom_{unit}min:no_0900_1000_rows")
    return None, errors


def _fetch_naver_window(stock_code: str, eval_date: date, *, timeout: int = 10) -> tuple[dict | None, list[str]]:
    code = _norm_stk_cd(stock_code)
    base_dt = eval_date.strftime("%Y%m%d")
    start = f"{base_dt}085900"
    end = f"{base_dt}100000"
    url = (
        f"https://api.stock.naver.com/chart/domestic/item/{code}/minute"
        f"?startDateTime={start}&endDateTime={end}"
    )
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json,text/plain,*/*",
        "Referer": f"https://m.stock.naver.com/domestic/stock/{code}/total",
    }
    try:
        res = requests.get(url, headers=headers, timeout=timeout)
        res.raise_for_status()
        data = res.json()
    except Exception as e:
        return None, [f"naver:{type(e).__name__}:{e}"]

    if isinstance(data, dict):
        data = data.get("priceInfos") or []
    rows: list[dict] = []
    for item in data if isinstance(data, list) else []:
        rows.append(
            {
                "time": item.get("localDateTime"),
                "open": item.get("openPrice"),
                "high": item.get("highPrice"),
                "low": item.get("lowPrice"),
                "close": item.get("currentPrice"),
                "volume": item.get("accumulatedTradingVolume"),
            }
        )
    parsed = parse_intraday_window_rows(rows, base_dt=base_dt, source_note="naver_minute_chart")
    if parsed:
        parsed["source"] = "naver"
        parsed["unit"] = "1"
        parsed["url"] = url
        return parsed, []
    return None, ["naver:no_0900_1000_rows"]


def get_strict_t1_intraday_window(stock_code: str, eval_date: date) -> dict:
    """
    Fetch T+1 09:00~10:00 intraday prices without daily OHLCV fallback.

    Order is fixed: Kiwoom 1-minute, Kiwoom 60-minute, then Naver minute chart.
    If every source fails, this raises so the optimizer cannot produce a
    partially skipped performance report.
    """
    code = _norm_stk_cd(stock_code)
    errors: list[str] = []
    parsed, e1 = _fetch_kiwoom_window(code, eval_date)
    errors.extend(e1)
    if parsed:
        return parsed

    parsed, e2 = _fetch_naver_window(code, eval_date)
    errors.extend(e2)
    if parsed:
        return parsed

    raise StrictIntradayUnavailable(
        f"strict intraday unavailable for {code} {eval_date.isoformat()}: {' | '.join(errors)}"
    )


def evaluate_t1_strict_intraday(
    *,
    stock_code: str,
    entry_price: float,
    eval_date: date,
) -> dict:
    """Evaluate the SORI T+1 rule using only the strict intraday window."""
    entry = float(entry_price or 0)
    if entry <= 0:
        raise ValueError("entry_price must be positive")

    try:
        window = get_strict_t1_intraday_window(stock_code, eval_date)
    except StrictIntradayUnavailable:
        no_trade = _zero_volume_eval_bar(stock_code, eval_date)
        if not no_trade:
            raise
        return {
            "day_open": entry,
            "t1_open": entry,
            "t1_high": entry,
            "t1_low": entry,
            "t1_close": entry,
            "t1_open_return": 0.0,
            "t1_return": -5.0,
            "t1_max": 0.0,
            "t1_min": 0.0,
            "hit_t1": 0,
            "hit_t2": 0,
            "hit_stop": 1,
            "mark_price": round(entry * 0.95, 4),
            "mh": 9,
            "mmc": 0,
            "outcome": "매도불가",
            "mnote": "T+1 09:00~10:00 no trade window; counted as sell-window failure",
            "source": "zero_volume_daily_status",
            "source_note": "zero_volume_sell_window_failure",
            "no_trade_window": True,
            "zero_volume_bar": no_trade,
        }
    t1_open = float(window["start_price"])
    t1_high = float(window["window_high"])
    t1_low = float(window["window_low"])
    t1_close = float(window["window_close"])
    t1_max = round((t1_high - entry) / entry * 100.0, 4)
    t1_min = round((t1_low - entry) / entry * 100.0, 4)
    t1_open_return = round((t1_open - entry) / entry * 100.0, 4)
    hit_t1 = 1 if t1_max >= 3.0 else 0
    hit_t2 = 1 if t1_max >= 5.0 else 0
    hit_stop = 1 if t1_min <= -5.0 else 0

    if hit_t2:
        mark_price = t1_high
        mark_hh, mark_mm = int(window["high_hh"]), int(window["high_mm"])
        t1_return = t1_max
        outcome = "승"
    elif hit_stop:
        mark_price = round(entry * 0.95, 4)
        mark_hh, mark_mm = int(window["low_hh"]), int(window["low_mm"])
        t1_return = -5.0
        outcome = "청산"
    elif hit_t1:
        mark_price = t1_high
        mark_hh, mark_mm = int(window["high_hh"]), int(window["high_mm"])
        t1_return = t1_max
        outcome = "승"
    elif t1_min < 0:
        mark_price = t1_low
        mark_hh, mark_mm = int(window["low_hh"]), int(window["low_mm"])
        t1_return = t1_min
        outcome = "패"
    else:
        mark_price = t1_high
        mark_hh, mark_mm = int(window["high_hh"]), int(window["high_mm"])
        t1_return = t1_max
        outcome = "승" if t1_return > 0 else "패"

    return {
        "day_open": t1_open,
        "t1_open": t1_open,
        "t1_high": t1_high,
        "t1_low": t1_low,
        "t1_close": t1_close,
        "t1_open_return": t1_open_return,
        "t1_return": round(float(t1_return), 4),
        "t1_max": t1_max,
        "t1_min": t1_min,
        "hit_t1": hit_t1,
        "hit_t2": hit_t2,
        "hit_stop": hit_stop,
        "mark_price": mark_price,
        "mh": mark_hh,
        "mmc": mark_mm,
        "outcome": outcome,
        "mnote": f"T+1 09:00~10:00 strict intraday ({window.get('source_note')})",
        "source": window.get("source"),
        "source_note": window.get("source_note"),
        "window": window,
    }


def _zero_volume_eval_bar(stock_code: str, eval_date: date) -> dict | None:
    """Confirm a market-day stock-level no-trade bar without using it as price fallback."""
    try:
        df = get_ohlcv_as_of(_norm_stk_cd(stock_code), eval_date, lookback=5)
    except Exception:
        return None
    if df is None or df.empty:
        return None
    row = df.iloc[-1]
    try:
        row_date = getattr(row, "name", None)
        if hasattr(row_date, "date") and row_date.date() != eval_date:
            return None
        volume = float(row.get("Volume", 0) or 0)
        if volume != 0:
            return None
        return {
            "date": eval_date.isoformat(),
            "open": float(row.get("Open", 0) or 0),
            "high": float(row.get("High", 0) or 0),
            "low": float(row.get("Low", 0) or 0),
            "close": float(row.get("Close", 0) or 0),
            "volume": volume,
        }
    except Exception:
        return None
