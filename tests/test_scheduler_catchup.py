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
        scheduler_state._WEEKLY_REPORT_STATE_PATH,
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
    async def no_pending():
        return True

    monkeypatch.setattr(jobs, "_retry_pending_noon_feedback", no_pending)
    async def skip_weekly(now):
        return None

    monkeypatch.setattr(jobs, "_send_missed_weekly_reports", skip_weekly)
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


def test_missed_weekly_reports_run_every_unsent_week_in_order(monkeypatch):
    calls = []
    now = _KST.localize(datetime(2026, 8, 26, 9, 0))

    async def fake_send(*, now_kst, report_friday):
        calls.append(report_friday.date().isoformat())
        return True

    monkeypatch.setattr(jobs, "_load_weekly_report_state", lambda: {"last_sent_week": "2026-08-07"})
    monkeypatch.setattr(jobs, "_send_weekly_report", fake_send)

    asyncio.run(jobs._send_missed_weekly_reports(now))

    assert calls == ["2026-08-14", "2026-08-21"]


def test_weekly_catchup_runs_even_when_market_is_closed(monkeypatch):
    fixed_now = _KST.localize(datetime(2026, 8, 29, 9, 0))  # 토요일
    calls = []

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is None else fixed_now.astimezone(tz)

    async def weekly(now):
        calls.append("weekly")

    monkeypatch.setattr(jobs, "datetime", FixedDateTime)
    monkeypatch.setattr(jobs, "_send_missed_weekly_reports", weekly)
    monkeypatch.setattr(jobs, "is_market_day", lambda now: False)
    async def no_pending():
        return True

    monkeypatch.setattr(jobs, "_retry_pending_noon_feedback", no_pending)

    asyncio.run(jobs.job_missed_schedule_catchup(None))

    assert calls == ["weekly"]


def test_latest_due_friday_changes_at_nine_pm():
    before = _KST.localize(datetime(2026, 8, 28, 20, 59))
    after = _KST.localize(datetime(2026, 8, 28, 21, 0))

    assert jobs._latest_due_friday(before).date().isoformat() == "2026-08-21"
    assert jobs._latest_due_friday(after).date().isoformat() == "2026-08-28"


def test_weekly_report_uses_monday_to_friday_and_records_after_send(monkeypatch):
    import stock.backtest as backtest
    import stock.toss_order_tracker as toss_tracker

    now = _KST.localize(datetime(2026, 8, 28, 21, 0))
    saved = []
    report_args = []

    def period_report(**kwargs):
        report_args.append(kwargs)
        return "주간 보고"

    async def send_report(*args, **kwargs):
        return True

    monkeypatch.setattr(backtest, "get_report_for_period", period_report)
    monkeypatch.setattr(toss_tracker, "sync_toss_executions_for_rec_dates", lambda *args, **kwargs: {"changed": 0})
    monkeypatch.setattr(jobs, "_send_with_plain_fallback", send_report)
    monkeypatch.setattr(jobs, "_load_weekly_report_state", lambda: {})
    monkeypatch.setattr(jobs, "_save_weekly_report_state", lambda state: saved.append(dict(state)) or True)
    monkeypatch.setattr(jobs, "_weekly_report_running", False)

    sent = asyncio.run(
        jobs._send_weekly_report(
            now_kst=now,
            report_friday=now,
        )
    )

    assert sent is True
    assert report_args[0]["since_date"] == datetime(2026, 8, 24).date()
    assert report_args[0]["until_date"] == datetime(2026, 8, 28).date()
    assert report_args[0]["actual_trades"] is True
    assert "2026년 8월 4째주" in report_args[0]["title"]
    assert saved[0]["last_sent_week"] == "2026-08-28"


def test_failed_weekly_report_is_not_recorded_as_complete(monkeypatch):
    import stock.backtest as backtest
    import stock.toss_order_tracker as toss_tracker

    now = _KST.localize(datetime(2026, 8, 28, 21, 0))
    saved = []

    async def fail_report(*args, **kwargs):
        return False

    monkeypatch.setattr(backtest, "get_report_for_period", lambda **kwargs: "주간 보고")
    monkeypatch.setattr(toss_tracker, "sync_toss_executions_for_rec_dates", lambda *args, **kwargs: {"changed": 0})
    monkeypatch.setattr(jobs, "_send_with_plain_fallback", fail_report)
    monkeypatch.setattr(jobs, "_load_weekly_report_state", lambda: {})
    monkeypatch.setattr(jobs, "_save_weekly_report_state", lambda state: saved.append(state) or True)
    monkeypatch.setattr(jobs, "_weekly_report_running", False)

    sent = asyncio.run(
        jobs._send_weekly_report(
            now_kst=now,
            report_friday=now,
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
    _, weekly_options = next(call for call in daily_calls if call[0] is jobs.job_weekly_report)
    assert weekly_options["days"] == (5,)
    assert weekly_options["time"].hour == 21
    assert weekly_options["time"].minute == 0
    assert all(options["name"] != "휴장일안내" for _, options in daily_calls)
    assert all(options["name"] != "월말리포트" for _, options in daily_calls)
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


def test_pending_noon_state_survives_restart_until_explicit_completion(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler_state, "_JOB_STATE_PATH", tmp_path / "job_state.json")
    scheduler_state._SESSION_JOB_STATE.clear()
    try:
        scheduler_state.add_pending_noon_feedback("2026-08-24")
        scheduler_state.update_pending_noon_feedback("2026-08-24", alerted=True)
        scheduler_state._SESSION_JOB_STATE.clear()  # 새 프로세스처럼 디스크에서 다시 읽기

        assert scheduler_state.load_pending_noon_feedback() == [
            {"rec_date": "2026-08-24", "alerted": True}
        ]
        assert scheduler_state.complete_pending_noon_feedback("2026-08-24") is True
        assert scheduler_state.load_pending_noon_feedback() == []
    finally:
        scheduler_state._SESSION_JOB_STATE.clear()


def test_failed_noon_completion_write_keeps_pending_state_in_memory(monkeypatch, tmp_path):
    good_path = tmp_path / "job_state.json"
    monkeypatch.setattr(scheduler_state, "_JOB_STATE_PATH", good_path)
    scheduler_state._SESSION_JOB_STATE.clear()
    try:
        scheduler_state.add_pending_noon_feedback("2026-08-24")
        blocker = tmp_path / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")
        monkeypatch.setattr(scheduler_state, "_JOB_STATE_PATH", blocker / "job_state.json")

        assert scheduler_state.complete_pending_noon_feedback("2026-08-24") is False
        assert scheduler_state.load_pending_noon_feedback()[0]["rec_date"] == "2026-08-24"
    finally:
        scheduler_state._SESSION_JOB_STATE.clear()


def test_noon_toss_failure_alerts_once_and_stays_pending(monkeypatch):
    import stock.toss_order_tracker as toss_tracker

    pending = [{"rec_date": "2026-08-24", "alerted": False}]
    sent = []

    def fail_sync(_rec_date):
        raise toss_tracker.TossExecutionSyncError("timeout")

    async def run_sync(func, *args):
        return func(*args)

    def update(_rec_date, **changes):
        pending[0].update(changes)
        return True

    monkeypatch.setattr(toss_tracker, "sync_toss_executions_for_rec_date", fail_sync)
    monkeypatch.setattr(jobs, "send_message_ok", lambda text: sent.append(text) or True)
    monkeypatch.setattr(jobs, "_load_pending_noon_feedback", lambda: [dict(pending[0])])
    monkeypatch.setattr(jobs, "_update_pending_noon_feedback", update)
    monkeypatch.setattr(jobs, "_run_sync", run_sync)

    assert asyncio.run(jobs._run_noon_feedback_for_rec_date("2026-08-24")) is False
    assert asyncio.run(jobs._run_noon_feedback_for_rec_date("2026-08-24")) is False
    assert len(sent) == 1
    assert pending[0]["alerted"] is True


def test_noon_dm_retry_resumes_after_last_successful_message(monkeypatch):
    import stock.backtest as backtest
    import stock.toss_order_tracker as toss_tracker
    import stock.v3_shadow_tracker as shadow

    pending = {"rec_date": "2026-08-24", "alerted": False}
    attempts = []
    fail_detail_two_once = {"value": True}

    monkeypatch.setattr(toss_tracker, "sync_toss_executions_for_rec_date", lambda _date: {"changed": 0})
    monkeypatch.setattr(backtest, "evaluate_pending_for_rec_date", lambda _date: [{"code": "1"}])
    monkeypatch.setattr(backtest, "get_evaluated_feedback_results_for_rec_date", lambda _date: [])
    monkeypatch.setattr(backtest, "build_feedback_stock_detail_reports", lambda _rows: ["detail-1", "detail-2", "detail-3"])
    monkeypatch.setattr(backtest, "build_feedback_summary_report", lambda _rows: "summary")
    monkeypatch.setattr(shadow, "evaluate_pending_v3_shadow_days", lambda: 0)
    monkeypatch.setattr(shadow, "build_v3_shadow_comparison", lambda: {})
    monkeypatch.setattr(jobs, "_load_pending_noon_feedback", lambda: [dict(pending)])

    def update(_rec_date, **changes):
        pending.update(changes)
        return True

    async def send(text, **_kwargs):
        attempts.append(text)
        if text == "detail-2" and fail_detail_two_once["value"]:
            fail_detail_two_once["value"] = False
            return False
        return True

    async def run_sync(func, *args):
        return func(*args)

    monkeypatch.setattr(jobs, "_update_pending_noon_feedback", update)
    monkeypatch.setattr(jobs, "_send_with_plain_fallback", send)
    monkeypatch.setattr(jobs, "_run_sync", run_sync)
    monkeypatch.setattr(jobs, "_record_noon_success", lambda _date, _now: True)

    assert asyncio.run(jobs._run_noon_feedback_for_rec_date("2026-08-24")) is False
    assert asyncio.run(jobs._run_noon_feedback_for_rec_date("2026-08-24")) is True
    assert sum("결과 분석 중" in text for text in attempts) == 1
    assert attempts.count("detail-1") == 1
    assert attempts.count("detail-2") == 2
    assert attempts.count("detail-3") == 1
    assert attempts.count("summary") == 1


def test_catchup_does_not_run_noon_twice_in_same_ten_minute_cycle(monkeypatch):
    calls = []

    async def pending_failed():
        calls.append("pending")
        return False

    async def noop_weekly(_now):
        return None

    async def noon(_context):
        calls.append("noon")

    monkeypatch.setattr(jobs, "_retry_pending_noon_feedback", pending_failed)
    monkeypatch.setattr(jobs, "_send_missed_weekly_reports", noop_weekly)
    monkeypatch.setattr(jobs, "is_market_day", lambda _now: True)
    monkeypatch.setattr(jobs, "_CATCHUP_JOBS", (("job_noon_feedback", time(12, 0), "정오"),))
    monkeypatch.setattr(jobs, "job_noon_feedback", noon)
    monkeypatch.setattr(jobs, "_load_job_state", lambda: {})
    monkeypatch.setattr(jobs, "_should_run_job_today", lambda *args, **kwargs: True)

    asyncio.run(jobs.job_missed_schedule_catchup(None))

    assert calls == ["pending"]
