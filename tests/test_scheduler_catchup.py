import asyncio
from datetime import datetime, time

import pytz

from scheduler import jobs
from scheduler import state as scheduler_state
from utils import market_calendar


_KST = pytz.timezone("Asia/Seoul")


def test_should_run_job_today_respects_time_and_current_day_state():
    scheduled = time(12, 0)
    before = _KST.localize(datetime(2026, 8, 24, 11, 59))
    after = _KST.localize(datetime(2026, 8, 24, 12, 1))

    assert not scheduler_state.should_run_job_today("job", scheduled, {}, now=before)
    assert scheduler_state.should_run_job_today("job", scheduled, {}, now=after)
    assert scheduler_state.should_run_job_today(
        "job",
        scheduled,
        {"job": "2026-08-23T20:00:00"},
        now=after,
    )
    assert not scheduler_state.should_run_job_today(
        "job",
        scheduled,
        {"job": "2026-08-24T12:00:00"},
        now=after,
    )


def test_scheduler_state_paths_are_absolute_and_inside_project_data():
    paths = (
        scheduler_state._DAILY_RECOMM_PATH,
        scheduler_state._FILTER_AUDIT_PATH,
        scheduler_state._MONTHLY_REPORT_STATE_PATH,
        scheduler_state._JOB_STATE_PATH,
    )

    assert all(path.is_absolute() for path in paths)
    assert all(path.parent == scheduler_state._DATA_DIR for path in paths)


def test_failed_job_state_write_does_not_repeat_in_same_process(monkeypatch, tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(scheduler_state, "_JOB_STATE_PATH", blocker / "job_state.json")
    scheduler_state._SESSION_JOB_STATE.clear()
    completed_at = _KST.localize(datetime(2026, 8, 25, 12, 30))

    try:
        saved = scheduler_state.record_job_run("job_noon_feedback", now=completed_at)
        state = scheduler_state.load_job_state()

        assert saved is False
        assert not scheduler_state.should_run_job_today(
            "job_noon_feedback",
            time(12, 0),
            state,
            now=_KST.localize(datetime(2026, 8, 25, 12, 40)),
        )
    finally:
        scheduler_state._SESSION_JOB_STATE.clear()


def test_catchup_runs_due_jobs_in_order_and_retries_unrecorded_failure(monkeypatch):
    completed = {}
    calls = []

    async def job_first(context):
        calls.append("first")
        completed["job_first"] = "2026-08-24T12:00:00"

    async def job_failed(context):
        calls.append("failed")
        raise RuntimeError("temporary failure")

    async def job_last(context):
        calls.append("last")
        completed["job_last"] = "2026-08-24T20:00:00"

    monkeypatch.setattr(jobs, "job_first", job_first, raising=False)
    monkeypatch.setattr(jobs, "job_failed", job_failed, raising=False)
    monkeypatch.setattr(jobs, "job_last", job_last, raising=False)
    monkeypatch.setattr(
        jobs,
        "_CATCHUP_JOBS",
        (
            ("job_first", time(12, 0), "first"),
            ("job_failed", time(15, 0), "failed"),
            ("job_last", time(20, 0), "last"),
        ),
    )
    monkeypatch.setattr(jobs, "is_market_day", lambda now: True)
    async def skip_monthly(now):
        return None

    monkeypatch.setattr(jobs, "_send_missed_month_reports", skip_monthly)
    monkeypatch.setattr(jobs, "_load_job_state", lambda: dict(completed))
    monkeypatch.setattr(
        jobs,
        "_should_run_job_today",
        lambda job_name, scheduled, state, now=None: job_name not in state,
    )

    asyncio.run(jobs.job_missed_schedule_catchup(None))

    assert calls == ["first", "failed", "last"]
    assert "job_failed" not in completed

    calls.clear()
    asyncio.run(jobs.job_missed_schedule_catchup(None))

    assert calls == ["failed"]


def test_missed_month_reports_run_every_unsent_completed_month_in_order(monkeypatch):
    calls = []
    now = _KST.localize(datetime(2026, 8, 25, 9, 0))

    async def fake_send(*, now_kst, force, report_month):
        calls.append(report_month.strftime("%Y-%m"))
        return True

    monkeypatch.setattr(jobs, "_load_monthly_report_state", lambda: {"last_sent_month": "2026-05"})
    monkeypatch.setattr(jobs, "_send_month_end_report", fake_send)

    asyncio.run(jobs._send_missed_month_reports(now))

    assert calls == ["2026-06", "2026-07"]


def test_monthly_catchup_runs_even_when_market_is_closed(monkeypatch):
    fixed_now = _KST.localize(datetime(2026, 8, 29, 9, 0))  # 토요일
    calls = []

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is None else fixed_now.astimezone(tz)

    async def monthly(now):
        calls.append("monthly")

    monkeypatch.setattr(jobs, "datetime", FixedDateTime)
    monkeypatch.setattr(jobs, "_send_missed_month_reports", monthly)
    monkeypatch.setattr(jobs, "is_market_day", lambda now: False)

    asyncio.run(jobs.job_missed_schedule_catchup(None))

    assert calls == ["monthly"]


def test_month_end_after_eight_pm_is_recovered_the_same_day(monkeypatch):
    calls = []
    now = _KST.localize(datetime(2026, 8, 31, 21, 0))

    async def fake_send(*, now_kst, force, report_month):
        calls.append(report_month.strftime("%Y-%m"))
        return True

    monkeypatch.setattr(jobs, "_load_monthly_report_state", lambda: {"last_sent_month": "2026-07"})
    monkeypatch.setattr(jobs, "_send_month_end_report", fake_send)

    asyncio.run(jobs._send_missed_month_reports(now))

    assert calls == ["2026-08"]


def test_month_report_uses_full_target_month_and_records_only_after_sends(monkeypatch):
    import stock.backtest as backtest

    now = _KST.localize(datetime(2026, 8, 25, 9, 0))
    july = _KST.localize(datetime(2026, 7, 1, 0, 0))
    periods = []
    saved = []

    def period_report(**kwargs):
        periods.append((kwargs["since_date"], kwargs["until_date"]))
        return "월간 성적표"

    def period_stats(**kwargs):
        return {
            "since_date": str(kwargs["since_date"]),
            "until_date": str(kwargs["until_date"]),
        }

    async def run_sync(func, *args):
        return func(*args)

    async def send_report(*args, **kwargs):
        return True

    monkeypatch.setattr(backtest, "get_report_for_period", period_report)
    monkeypatch.setattr(backtest, "get_period_outcome_stats", period_stats)
    monkeypatch.setattr(backtest, "generate_monthly_ai_report", lambda **kwargs: "")
    monkeypatch.setattr(jobs, "_run_sync", run_sync)
    monkeypatch.setattr(jobs, "send_message", lambda text: True)
    monkeypatch.setattr(jobs, "_send_with_plain_fallback", send_report)
    monkeypatch.setattr(jobs, "_load_monthly_report_state", lambda: {})
    monkeypatch.setattr(jobs, "_save_monthly_report_state", lambda state: saved.append(dict(state)) or True)
    monkeypatch.setattr(jobs, "_monthly_report_running", False)

    sent = asyncio.run(
        jobs._send_month_end_report(
            now_kst=now,
            force=True,
            report_month=july,
        )
    )

    assert sent is True
    assert periods == [(datetime(2026, 7, 1).date(), datetime(2026, 7, 31).date())]
    assert saved[0]["last_sent_month"] == "2026-07"


def test_failed_month_report_is_not_recorded_as_complete(monkeypatch):
    import stock.backtest as backtest

    now = _KST.localize(datetime(2026, 8, 25, 9, 0))
    saved = []

    async def run_sync(func, *args):
        return func(*args)

    async def fail_report(*args, **kwargs):
        return False

    monkeypatch.setattr(backtest, "get_report_for_period", lambda **kwargs: "월간 성적표")
    monkeypatch.setattr(backtest, "get_period_outcome_stats", lambda **kwargs: {})
    monkeypatch.setattr(backtest, "generate_monthly_ai_report", lambda **kwargs: "")
    monkeypatch.setattr(jobs, "_run_sync", run_sync)
    monkeypatch.setattr(jobs, "send_message", lambda text: True)
    monkeypatch.setattr(jobs, "_send_with_plain_fallback", fail_report)
    monkeypatch.setattr(jobs, "_load_monthly_report_state", lambda: {})
    monkeypatch.setattr(jobs, "_save_monthly_report_state", lambda state: saved.append(state) or True)
    monkeypatch.setattr(jobs, "_monthly_report_running", False)

    sent = asyncio.run(
        jobs._send_month_end_report(
            now_kst=now,
            force=True,
            report_month=_KST.localize(datetime(2026, 7, 1)),
        )
    )

    assert sent is False
    assert saved == []


def test_setup_jobs_checks_catchup_after_five_seconds_then_every_ten_minutes():
    repeating_calls = []
    daily_calls = []

    class FakeJobQueue:
        def get_jobs_by_name(self, name):
            return []

        def run_repeating(self, callback, **kwargs):
            repeating_calls.append((callback, kwargs))

        def run_daily(self, callback, **kwargs):
            daily_calls.append((callback, kwargs))

    class FakeApplication:
        job_queue = FakeJobQueue()

    jobs.setup_jobs(FakeApplication())

    _, options = next(
        call for call in repeating_calls if call[0] is jobs.job_missed_schedule_catchup
    )
    assert options["first"] == 5
    assert options["interval"] == 600
    assert options["job_kwargs"] == {
        "max_instances": 1,
        "coalesce": True,
        "misfire_grace_time": 300,
    }

    weekdays_by_callback = {
        callback: options["days"]
        for callback, options in daily_calls
        if callback in {
            jobs.job_noon_feedback,
            jobs.job_swing_recommendation,
            jobs.job_close_issue_check,
        }
    }
    assert weekdays_by_callback == {
        jobs.job_noon_feedback: (1, 2, 3, 4, 5),
        jobs.job_swing_recommendation: (1, 2, 3, 4, 5),
        jobs.job_close_issue_check: (1, 2, 3, 4, 5),
    }
    assert all(options["name"] != "휴장일안내" for _, options in daily_calls)
    assert all(name != "job_holiday_notice" for name, _, _ in jobs._CATCHUP_JOBS)


def test_monthly_holiday_update_logs_without_sending_management_dm(monkeypatch):
    fixed_now = _KST.localize(datetime(2026, 8, 25, 10, 0))
    sent_messages = []
    updated_at = []

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is None else fixed_now.astimezone(tz)

    async def fake_run_sync(func, *args):
        return func(*args)

    def fake_update_next_month(now):
        updated_at.append(now)
        return ["2026-09-25"]

    monkeypatch.setattr(jobs, "datetime", FixedDateTime)
    monkeypatch.setattr(jobs, "_run_sync", fake_run_sync)
    monkeypatch.setattr(jobs, "send_message", sent_messages.append)
    monkeypatch.setattr(market_calendar, "update_next_month", fake_update_next_month)
    monkeypatch.setattr(market_calendar, "is_tomorrow_market_day", lambda: True)

    asyncio.run(jobs.job_update_holidays(None))

    assert updated_at == [fixed_now]
    assert sent_messages == []


def test_ten_am_holiday_notice_sends_one_message(monkeypatch):
    fixed_now = _KST.localize(datetime(2026, 8, 14, 10, 0))
    sent_messages = []

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is None else fixed_now.astimezone(tz)

    async def fake_run_sync(func, *args):
        return func(*args)

    monkeypatch.setattr(jobs, "datetime", FixedDateTime)
    monkeypatch.setattr(jobs, "_run_sync", fake_run_sync)
    monkeypatch.setattr(jobs, "send_message", sent_messages.append)
    monkeypatch.setattr(market_calendar, "is_tomorrow_market_day", lambda: False)

    asyncio.run(jobs.job_update_holidays(None))

    assert len(sent_messages) == 1
    assert "내일 휴장 안내(10시)" in sent_messages[0]
