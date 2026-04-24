from datetime import datetime, timezone

from news import news_db


def test_utc_naive_now_has_no_tzinfo():
    now = news_db._utc_naive_now()
    assert now.tzinfo is None


def test_to_utc_naive_from_aware_kst():
    kst_dt = datetime(2026, 4, 24, 9, 0, 0, tzinfo=news_db._KST)
    out = news_db._to_utc_naive(kst_dt)
    assert out.tzinfo is None
    assert out.hour == 0
    assert out.minute == 0


def test_to_utc_naive_from_aware_utc():
    utc_dt = datetime(2026, 4, 24, 0, 0, 0, tzinfo=timezone.utc)
    out = news_db._to_utc_naive(utc_dt)
    assert out == datetime(2026, 4, 24, 0, 0, 0)


def test_to_utc_naive_treats_naive_as_kst():
    naive = datetime(2026, 4, 24, 9, 0, 0)
    out = news_db._to_utc_naive(naive)
    assert out == datetime(2026, 4, 24, 0, 0, 0)


def test_kst_day_start_utc_naive_maps_to_kst_midnight():
    out = news_db._kst_day_start_utc_naive()
    as_kst = out.replace(tzinfo=timezone.utc).astimezone(news_db._KST)
    assert as_kst.hour == 0
    assert as_kst.minute == 0
    assert as_kst.second == 0


def test_kst_since_utc_naive_keeps_kst_hour():
    out = news_db._kst_since_utc_naive(days_back=1, since_hour=15)
    as_kst = out.replace(tzinfo=timezone.utc).astimezone(news_db._KST)
    assert as_kst.hour == 15
    assert as_kst.minute == 0
    assert as_kst.second == 0
