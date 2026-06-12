from datetime import date, datetime

import pytz

from stock import backtest


def test_previous_market_day_skips_weekend(monkeypatch):
    kst = pytz.timezone("Asia/Seoul")

    def fake_is_market_day(dt):
        return dt.weekday() < 5

    monkeypatch.setattr(backtest, "is_market_day", fake_is_market_day)

    assert backtest.previous_market_day(date(2026, 6, 15)) == date(2026, 6, 12)


def test_previous_market_day_skips_holiday(monkeypatch):
    holiday = date(2026, 6, 11)

    def fake_is_market_day(dt):
        return dt.weekday() < 5 and dt.date() != holiday

    monkeypatch.setattr(backtest, "is_market_day", fake_is_market_day)

    assert backtest.previous_market_day(date(2026, 6, 12)) == date(2026, 6, 10)


def test_next_market_day_skips_holiday_and_weekend(monkeypatch):
    holiday = date(2026, 6, 12)

    def fake_is_market_day(dt):
        return dt.weekday() < 5 and dt.date() != holiday

    monkeypatch.setattr(backtest, "is_market_day", fake_is_market_day)

    assert backtest.next_market_day(date(2026, 6, 11)) == date(2026, 6, 15)
