from boot_catchup import _JOBS
from news import realtime_alerts, scheduler


def test_archived_telegram_features_are_disabled():
    assert scheduler.ENABLE_MORNING_NEWS_REPORT is False
    assert realtime_alerts.ENABLE_ETF_NAV_ALERTS is False
    assert realtime_alerts.ENABLE_FEAR_VOLATILITY_ALERTS is False


def test_morning_news_is_not_caught_up():
    assert all(job[0] != "job_morning_review" for job in _JOBS)
