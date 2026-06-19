# Disabled Telegram Features

Archived on 2026-06-09.

These features are intentionally kept in the codebase, but are not used for now.
They were too noisy for the current SORI workflow, where the important Telegram
messages are the 12:00 feedback and the 15:00 overnight recommendation cycle.

## Disabled Now

- Morning news report

  Original code: `news/scheduler.py::job_morning_review`

  Current switch: `news.scheduler.ENABLE_MORNING_NEWS_REPORT = False`

  Catch-up status: removed from `boot_catchup._JOBS`

- ETF NAV gap alert

  Original code: `news/realtime_alerts.py::job_realtime_alerts`

  Current switch: `news.realtime_alerts.ENABLE_ETF_NAV_ALERTS = False`

- Fear / volatility warning

  Original code: `news/realtime_alerts.py::job_realtime_alerts`

  Current switch: `news.realtime_alerts.ENABLE_FEAR_VOLATILITY_ALERTS = False`

- 19:30 evening signal scan

  Archived code: `archive/disabled/evening_signal_job.py`

  Current status: not scheduled in `news.scheduler.setup_jobs()`

  Catch-up status: removed from `boot_catchup._JOBS` by `_DISABLED_JOBS`

## Still Active

- 12:00 detailed feedback
- 14:50 internal news digest build
- 15:00 overnight recommendations
- 20:00 close recheck
- Month-end report
- Holiday update / notice
- Short squeeze realtime scan

## Restore

To restore the morning news report, set `ENABLE_MORNING_NEWS_REPORT = True` and
remove `job_morning_review` from `_DISABLED_JOBS` in `boot_catchup.py`.

To restore ETF NAV or fear / volatility alerts, set the matching switch in
`news/realtime_alerts.py` to `True`.

To restore the 19:30 evening signal scan, move
`archive/disabled/evening_signal_job.py::job_swing_recommendation_evening` back
into `news/scheduler.py`, register it in `setup_jobs()`, and remove
`job_swing_recommendation_evening` from `_DISABLED_JOBS` in `boot_catchup.py`.
