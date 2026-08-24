"""한국 거래일 판정과 공휴일 저장을 검사한다."""

from datetime import datetime

import pytz

from utils import market_calendar

_KST = pytz.timezone("Asia/Seoul")


def setup_function():
    market_calendar._get_holidays_cached.cache_clear()


def teardown_function():
    market_calendar._get_holidays_cached.cache_clear()


def test_may_first_weekday_is_not_market_day_when_missing_from_json_list():
    _2026_before = datetime(2026, 5, 1, 12, 0, 0).weekday()
    assert _2026_before < 5  # 평일 (불변 전제)

    data = {"2026": ["2026-01-01", "2026-05-05"]}

    merged = market_calendar._merged_calendar_dates(
        2026, set(data["2026"])
    )
    assert "2026-05-01" in merged


def test_2026_may_first_not_trading_via_is_market_day():
    dt = _KST.localize(datetime(2026, 5, 1, 10, 0, 0))
    assert market_calendar.is_market_day(dt) is False


def test_some_weekday_in_2026_is_market_day():
    h = market_calendar.get_holidays(2026)
    for month in range(1, 13):
        for day in range(1, 29):
            d = datetime(2026, month, day)
            if d.weekday() >= 5:
                continue
            s = d.strftime("%Y-%m-%d")
            if s not in h:
                dt = _KST.localize(datetime(2026, month, day, 10, 0))
                assert market_calendar.is_market_day(dt) is True
                return
    raise AssertionError("expected a non-holiday weekday in 2026")


def test_year_end_krx_closure_is_not_market_day():
    assert market_calendar.is_market_day(datetime(2026, 12, 31, 10, 0)) is False


def test_year_end_closure_moves_to_previous_business_day_when_december_31_is_weekend():
    extras = market_calendar._krx_extra_non_trading_dates(2023)
    assert "2023-12-29" in extras  # 12월 31일은 일요일


def test_day_after_substitute_holiday_is_market_day():
    substitute_holiday = datetime(2026, 8, 17, 10, 0)
    next_day = datetime(2026, 8, 18, 10, 0)
    assert market_calendar.is_market_day(substitute_holiday) is False
    assert market_calendar.is_market_day(next_day) is True


def test_friday_after_thursday_holiday_is_market_day(monkeypatch):
    monkeypatch.setattr(
        market_calendar,
        "get_holidays",
        lambda year: {"2026-08-13"},
    )
    assert market_calendar.is_market_day(datetime(2026, 8, 13, 10, 0)) is False
    assert market_calendar.is_market_day(datetime(2026, 8, 14, 10, 0)) is True


def test_get_holidays_does_not_create_missing_file(monkeypatch, tmp_path):
    missing_path = tmp_path / "data" / "holidays.json"
    monkeypatch.setattr(market_calendar, "_HOLIDAY_PATH", missing_path)

    result = market_calendar.get_holidays(2026)

    assert result
    assert not missing_path.exists()


def test_get_holidays_uses_memory_cache(monkeypatch):
    calls = []

    def fake_load_all():
        calls.append(True)
        return {"2026": ["2026-01-01"]}

    monkeypatch.setattr(market_calendar, "_load_all", fake_load_all)
    market_calendar.get_holidays(2026)
    market_calendar.get_holidays(2026)

    assert len(calls) == 1


def test_update_next_month_handles_month_end_and_year_end(monkeypatch):
    requested_years = []

    def fake_update_year(year):
        requested_years.append(year)
        return ["2026-09-01", "2027-01-01"]

    monkeypatch.setattr(market_calendar, "update_year", fake_update_year)

    september = market_calendar.update_next_month(datetime(2026, 8, 31, 10, 0))
    january = market_calendar.update_next_month(datetime(2026, 12, 31, 10, 0))

    assert september == ["2026-09-01"]
    assert january == ["2027-01-01"]
    assert requested_years == [2026, 2027]
