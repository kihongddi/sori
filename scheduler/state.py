from __future__ import annotations

import json
import logging
import os
import tempfile
from copy import deepcopy
from datetime import datetime, time
from pathlib import Path
from threading import RLock

import pytz

logger = logging.getLogger("sori.scheduler.state")

_KST = pytz.timezone("Asia/Seoul")
_SORI_ROOT = Path(__file__).resolve().parents[1]
_DATA_DIR = _SORI_ROOT / "data"
_DAILY_RECOMM_PATH = _DATA_DIR / "daily_recommendations.json"
_FILTER_AUDIT_PATH = _SORI_ROOT / "research" / "filter_audit.json"
_WEEKLY_REPORT_STATE_PATH = _DATA_DIR / "weekly_report_state.json"
_JOB_STATE_PATH = _DATA_DIR / "job_state.json"
_RETIRED_ITEM_FIELDS = {"news_issues", "news_summary", "news_count", "ai_verdict", "ai_hold_reason"}
_SESSION_JOB_STATE: dict[str, object] = {}
_PENDING_NOON_KEY = "pending_noon_feedback"
_SWING_PROGRESS_KEY = "swing_recommendation_progress"
_STATE_LOCK = RLock()


def _load_json(path: Path, label: str, *, strict: bool = False) -> dict:
    try:
        if not path.exists():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"{label}: 객체 형식이 아닙니다")
        return payload
    except Exception as e:
        logger.warning("%s 로드 실패: %s", label, e)
        if strict:
            raise OSError(f"{label} 읽기 실패 — 기존 기록을 보존합니다") from e
        return {}


def _save_json(path: Path, payload: dict, label: str) -> bool:
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.",
            suffix=".tmp", delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        return True
    except Exception as e:
        logger.warning("%s 저장 실패: %s", label, e)
        return False
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning("%s 임시 파일 정리 실패", label)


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
    return _clean_recommendation_store(
        _load_json(_DAILY_RECOMM_PATH, "daily recommendations")
    )


def save_daily_recommendations(payload: dict) -> bool:
    return _save_json(
        _DAILY_RECOMM_PATH,
        _clean_recommendation_store(payload),
        "daily recommendations",
    )


def save_today_recommendations(items: list[dict], now: datetime | None = None) -> bool:
    now = now or datetime.now(tz=_KST)
    key = now.strftime("%Y-%m-%d")
    with _STATE_LOCK:
        store = _load_json(_DAILY_RECOMM_PATH, "daily recommendations", strict=True)
        store[key] = {
            "created_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
            "items": items,
        }
        return save_daily_recommendations(store)





def save_today_filter_audit(audit: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now(tz=_KST)
    key = now.strftime("%Y-%m-%d")
    row = {
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "audit": audit or {},
    }
    # 과거 전체 파일을 매 추천마다 다시 읽거나 덮어쓰지 않는다.
    return _save_json(_FILTER_AUDIT_PATH.with_suffix("") / f"{key}.json", row, "filter_audit")


def load_weekly_report_state() -> dict:
    return _load_json(_WEEKLY_REPORT_STATE_PATH, "weekly_report_state")


def save_weekly_report_state(state: dict) -> bool:
    return _save_json(_WEEKLY_REPORT_STATE_PATH, state, "weekly_report_state")


def load_job_state() -> dict:
    """정기 작업의 마지막 완료 시각을 읽는다."""
    with _STATE_LOCK:
        state = _load_json(_JOB_STATE_PATH, "job_state.json", strict=True)
        state.update(deepcopy(_SESSION_JOB_STATE))
        return state


def load_swing_progress(rec_date: str) -> dict:
    """당일 추천만 복구한다. 지난 날짜의 추천은 새로 발송하지 않는다."""
    row = load_job_state().get(_SWING_PROGRESS_KEY) or {}
    if not isinstance(row, dict):
        raise ValueError("추천 복구 기록 형식 오류 — 기존 기록을 보존합니다")
    return row if row.get("rec_date") == rec_date else {"rec_date": rec_date}


def save_swing_progress(progress: dict) -> bool:
    """전송 확인 뒤 디스크 장애가 나도 같은 프로세스에서는 확인 내역을 보존한다."""
    with _STATE_LOCK:
        state = load_job_state()
        state[_SWING_PROGRESS_KEY] = deepcopy(progress)
        _SESSION_JOB_STATE[_SWING_PROGRESS_KEY] = deepcopy(progress)
        return _save_json(_JOB_STATE_PATH, state, "추천 복구 상태")


def complete_swing_recommendation(now: datetime) -> bool:
    """필수 저장·발송을 마친 호출만 사용. 완료 저장 실패는 미완료로 유지한다."""
    with _STATE_LOCK:
        state = load_job_state()
        completed_at = now.strftime("%Y-%m-%dT%H:%M:%S")
        state["job_swing_recommendation"] = completed_at
        state.pop(_SWING_PROGRESS_KEY, None)
        if not _save_json(_JOB_STATE_PATH, state, "추천 완료 기록"):
            return False
        _SESSION_JOB_STATE["job_swing_recommendation"] = completed_at
        _SESSION_JOB_STATE.pop(_SWING_PROGRESS_KEY, None)
        return True


def _parse_job_run_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").strip())
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return _KST.localize(parsed)
    return parsed.astimezone(_KST)


def should_run_job_today(
    job_name: str,
    scheduled_time: time,
    state: dict,
    *,
    now: datetime | None = None,
) -> bool:
    """오늘 예정 시각이 지났고 아직 완료 기록이 없으면 True를 반환한다."""
    now = now or datetime.now(tz=_KST)
    if now.tzinfo is None:
        now = _KST.localize(now)
    else:
        now = now.astimezone(_KST)

    scheduled_today = _KST.localize(
        datetime.combine(now.date(), scheduled_time.replace(tzinfo=None))
    )
    if now < scheduled_today:
        return False

    last_run = _parse_job_run_time(state.get(job_name, ""))
    return last_run is None or last_run < scheduled_today


def record_job_run(job_name: str, now: datetime | None = None) -> bool:
    """정상 스케줄 실행 후 기록해 누락 복구의 중복 실행을 막는다."""
    now = now or datetime.now(tz=_KST)
    with _STATE_LOCK:
        state = load_job_state()
        completed_at = now.strftime("%Y-%m-%dT%H:%M:%S")
        state[job_name] = completed_at
        _SESSION_JOB_STATE[job_name] = completed_at
        return _save_json(_JOB_STATE_PATH, state, f"job_state.json 기록 ({job_name})")


def load_pending_noon_feedback() -> list[dict]:
    rows = load_job_state().get(_PENDING_NOON_KEY) or []
    if not isinstance(rows, list):
        return []
    out: list[dict] = []
    for row in rows:
        if isinstance(row, str):
            row = {"rec_date": row, "alerted": False}
        if isinstance(row, dict) and str(row.get("rec_date") or ""):
            out.append(dict(row))
    return sorted(out, key=lambda row: str(row.get("rec_date") or ""))


def save_pending_noon_feedback(rows: list[dict]) -> bool:
    cleaned = sorted(
        [dict(row) for row in rows if isinstance(row, dict) and str(row.get("rec_date") or "")],
        key=lambda row: str(row.get("rec_date") or ""),
    )
    with _STATE_LOCK:
        state = load_job_state()
        state[_PENDING_NOON_KEY] = cleaned
        _SESSION_JOB_STATE[_PENDING_NOON_KEY] = cleaned
        return _save_json(_JOB_STATE_PATH, state, "job_state.json 정오 피드백 대기 기록")


def add_pending_noon_feedback(rec_date: str) -> dict:
    key = str(rec_date or "")[:10]
    rows = load_pending_noon_feedback()
    for row in rows:
        if row.get("rec_date") == key:
            return row
    row = {"rec_date": key, "alerted": False}
    rows.append(row)
    if not save_pending_noon_feedback(rows):
        raise OSError("정오 피드백 대기 상태를 저장하지 못했습니다.")
    return row


def update_pending_noon_feedback(rec_date: str, **changes) -> bool:
    rows = load_pending_noon_feedback()
    key = str(rec_date or "")[:10]
    for row in rows:
        if row.get("rec_date") == key:
            row.update(changes)
            return save_pending_noon_feedback(rows)
    return False


def complete_pending_noon_feedback(rec_date: str) -> bool:
    key = str(rec_date or "")[:10]
    with _STATE_LOCK:
        rows = [row for row in load_pending_noon_feedback() if row.get("rec_date") != key]
        state = load_job_state()
        state[_PENDING_NOON_KEY] = rows
        if not _save_json(_JOB_STATE_PATH, state, "job_state.json 정오 피드백 완료 기록"):
            return False
        _SESSION_JOB_STATE[_PENDING_NOON_KEY] = rows
        return True
