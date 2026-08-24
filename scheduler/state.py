from __future__ import annotations

import calendar
import json
import logging
from datetime import datetime
from pathlib import Path

import pytz

logger = logging.getLogger("sori.scheduler.state")

_KST = pytz.timezone("Asia/Seoul")
_DAILY_RECOMM_PATH = Path("data/daily_recommendations.json")
_FILTER_AUDIT_PATH = Path("data/filter_audit.json")
_MONTHLY_REPORT_STATE_PATH = Path("data/monthly_report_state.json")
_JOB_STATE_PATH = Path("data/job_state.json")
_RETIRED_ITEM_FIELDS = {"news_issues", "news_summary", "news_count", "ai_verdict", "ai_hold_reason"}


def _clean_recommendation_store(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    for block in payload.values():
        if not isinstance(block, dict):
            continue
        for item in block.get("items") or []:
            if not isinstance(item, dict):
                continue
            for field in _RETIRED_ITEM_FIELDS:
                item.pop(field, None)
            breakdown = item.get("score_breakdown")
            if isinstance(breakdown, dict):
                breakdown.pop("news", None)
                breakdown.pop("news_count", None)
                weights = breakdown.get("weights")
                if isinstance(weights, dict):
                    weights.pop("news", None)
                factors = breakdown.get("factors")
                if isinstance(factors, dict):
                    factors.pop("negative_news_hits", None)
    return payload


def load_daily_recommendations() -> dict:
    try:
        if _DAILY_RECOMM_PATH.exists():
            return _clean_recommendation_store(
                json.loads(_DAILY_RECOMM_PATH.read_text(encoding="utf-8"))
            )
    except Exception as e:
        logger.warning("daily recommendations 로드 실패: %s", e)
    return {}


def save_daily_recommendations(payload: dict) -> None:
    try:
        _DAILY_RECOMM_PATH.parent.mkdir(parents=True, exist_ok=True)
        _DAILY_RECOMM_PATH.write_text(
            json.dumps(_clean_recommendation_store(payload), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("daily recommendations 저장 실패: %s", e)


def save_today_recommendations(items: list[dict], now: datetime | None = None) -> None:
    now = now or datetime.now(tz=_KST)
    key = now.strftime("%Y-%m-%d")
    store = load_daily_recommendations()
    store[key] = {
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "items": items,
    }
    save_daily_recommendations(store)


def load_filter_audit() -> dict:
    try:
        if _FILTER_AUDIT_PATH.exists():
            return json.loads(_FILTER_AUDIT_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("filter_audit 로드 실패: %s", e)
    return {}


def save_filter_audit(payload: dict) -> None:
    try:
        _FILTER_AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        _FILTER_AUDIT_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("filter_audit 저장 실패: %s", e)


def save_today_filter_audit(audit: dict, now: datetime | None = None) -> None:
    now = now or datetime.now(tz=_KST)
    key = now.strftime("%Y-%m-%d")
    store = load_filter_audit()
    store[key] = {
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "audit": audit or {},
    }
    save_filter_audit(store)


def load_monthly_report_state() -> dict:
    try:
        if _MONTHLY_REPORT_STATE_PATH.exists():
            return json.loads(_MONTHLY_REPORT_STATE_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("monthly_report_state 로드 실패: %s", e)
    return {}


def save_monthly_report_state(state: dict) -> None:
    try:
        _MONTHLY_REPORT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _MONTHLY_REPORT_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("monthly_report_state 저장 실패: %s", e)


def is_month_end_kst(now: datetime) -> bool:
    last_day = calendar.monthrange(now.year, now.month)[1]
    return now.day == last_day


def record_job_run(job_name: str, now: datetime | None = None) -> None:
    """정상 스케줄 실행 후 job_state.json에 기록해 boot catch-up 중복을 막는다."""
    now = now or datetime.now(tz=_KST)
    try:
        state = json.loads(_JOB_STATE_PATH.read_text(encoding="utf-8")) if _JOB_STATE_PATH.exists() else {}
    except Exception:
        state = {}
    state[job_name] = now.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        _JOB_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _JOB_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("job_state.json 기록 실패 (%s): %s", job_name, e)
