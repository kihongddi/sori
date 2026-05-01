"""휴장일 판정: 파일만으로는 빠진 날짜가 있어도 패키지·거래소 휴무와 합쳐야 한다."""

from datetime import datetime

import pytz

from utils import market_calendar

_KST = pytz.timezone("Asia/Seoul")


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
