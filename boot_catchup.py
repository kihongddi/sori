# boot_catchup.py
# 부팅 시 놓친 스케줄(catch-up)을 실행하는 파일
#
# 설계 원칙:
#   - 오류가 텔레그램으로 전파되지 않는다 (로그만)
#   - 각 job은 독립적으로 실행, 하나 실패핏 다음 job 계속
#   - asyncio.run()으로 async job을 동기 호출 (main.py 시작 직후, 봇 루프 이전)

import json
import logging
from datetime import datetime, time, timedelta
from pathlib import Path

import pytz
from utils.market_calendar import is_market_day

logger = logging.getLogger("sori.boot_catchup")

_KST = pytz.timezone("Asia/Seoul")
_STATE_PATH = Path("data/job_state.json")
_WEEKDAYS = (0, 1, 2, 3, 4)

# (job_name, scheduled_time, 설명)
_JOBS = [
    ("job_morning_review", time(7, 0), "아침 뉴스 브리핑"),
    ("job_noon_feedback", time(12, 0), "정오 피드백"),
    ("job_news_digest", time(14, 50), "뉴스 다이제스트"),
    ("job_swing_recommendation", time(15, 0), "오버나이트 추천"),
    ("job_swing_recommendation_evening", time(19, 30), "야간 추천"),
    ("job_holiday_notice", time(20, 0), "휴장 안내"),
]


def _load_state() -> dict:
    if _STATE_PATH.exists():
        try:
            return json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("job_state.json 로드 실패: %s", e)
    return {}


def _save_state(state: dict):
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.error("job_state.json 저장 실패: %s", e)


def _today_str() -> str:
    return datetime.now(tz=_KST).strftime("%Y-%m-%d")


def _is_market_day() -> bool:
    return is_market_day(datetime.now(tz=_KST))


def _should_run(job_name: str, scheduled: time, state: dict) -> bool:
    """오늘 아직 실행 안 했고, scheduled time이 이미 지났으면 True"""
    now = datetime.now(tz=_KST)
    today = _today_str()

    # 오늘 이미 실행됐는지
    last_run = state.get(job_name, "")
    if last_run.startswith(today):
        return False

    # scheduled time이 지났는지
    scheduled_dt = now.replace(
        hour=scheduled.hour, minute=scheduled.minute, second=0, microsecond=0
    )
    if now < scheduled_dt:
        return False

    return True


def _run_job_sync(job_name: str, module_path: str, func_name: str) -> bool:
    """async job 함수를 동기적으로 실행. 실패핏 False."""
    try:
        import asyncio
        import importlib

        mod = importlib.import_module(module_path)
        func = getattr(mod, func_name)

        # scheduler job들은 async이고 context 인자를 받지만 실제로 사용 안 함
        asyncio.run(func(None))
        logger.info("Catch-up 실행 완료: %s", job_name)
        return True
    except Exception as e:
        logger.error("Catch-up 실행 실패 (%s): %s", job_name, e, exc_info=True)
        return False


def run_catchup():
    """
    main.py 시작 직후 호출.
    오늘 놓친 스케줄을 식별하고 순차 실행.
    """
    if not _is_market_day():
        logger.info("주말/휴장일 — boot catch-up skip")
        return

    state = _load_state()
    now = datetime.now(tz=_KST)
    logger.info("Boot catch-up 시작 — 현재: %s", now.strftime("%H:%M"))

    updated = False
    for job_name, scheduled, desc in _JOBS:
        if _should_run(job_name, scheduled, state):
            logger.info(
                "Missed job 발견: %s (%s, scheduled %s)",
                job_name, desc, scheduled.strftime("%H:%M"),
            )
            success = _run_job_sync(job_name, "news.scheduler", job_name)
            if success:
                state[job_name] = now.strftime("%Y-%m-%dT%H:%M:%S")
                updated = True
            # 실패핏 다음 job 계속

    if updated:
        _save_state(state)
        logger.info("Boot catch-up 완료 — state 저장됨")
    else:
        logger.info("Boot catch-up — missed job 없음")
