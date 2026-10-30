"""가짜 시세·AI·텔레그램과 임시 파일로 추천 실패/복구를 직접 검사한다."""

import asyncio
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

from scheduler import jobs, state
from stock import analyzer, backtest, data, screener, theme_mapper, v3_shadow_tracker
from telegram_bot import sender

_real_error_alert = sender.send_error_alert


@pytest.fixture
def delivery(monkeypatch, tmp_path):
    fixed = jobs._KST.localize(datetime(2026, 10, 16, 15, 0))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed if tz is None else fixed.astimezone(tz)

    for name, filename in (("_JOB_STATE_PATH", "jobs.json"), ("_DAILY_RECOMM_PATH", "daily.json"),
                           ("_FILTER_AUDIT_PATH", "audit.json")):
        monkeypatch.setattr(state, name, tmp_path / filename)
    monkeypatch.setattr(state, "_SESSION_JOB_STATE", {})
    monkeypatch.setattr(jobs, "datetime", Clock)
    monkeypatch.setattr(jobs, "is_market_day", lambda _now: True)
    monkeypatch.setattr(jobs, "_swing_reco_running", False)
    monkeypatch.setattr(jobs, "_is_nxt_code", lambda _code: False)
    run = SimpleNamespace(sent=[], collected=0, analyzed=[], recorded=[], errors=[], fail=None)
    run.stocks = [
        {"stock_code": "000001", "name": "시험하나", "bucket": "main", "theme": "시험A", "current_price": 10000},
        {"stock_code": "000002", "name": "시험둘", "bucket": "risk", "theme": "시험B", "current_price": 20000},
    ]

    def collect(**kwargs):
        run.collected += 1
        return deepcopy(run.stocks)

    async def analyze(stock):
        run.analyzed.append(stock["stock_code"])
        return "선정 근거: 계산 자료가 준비되어 있습니다.\n• 거래량 확인"

    def record(stock, rec_date=None):
        run.recorded.append((stock["stock_code"], rec_date, stock["current_price"]))
        return True

    def send(text):
        run.sent.append(text)
        return not (run.fail and run.fail(text))

    monkeypatch.setattr(theme_mapper, "get_rising_themes", lambda **kwargs: [])
    monkeypatch.setattr(theme_mapper, "get_broad_swing_candidates", collect)
    monkeypatch.setattr(screener, "screen_stocks", lambda candidates, **kwargs: {
        "main": [candidates[0]], "risk": candidates[1:], "filter_audit": {"scanned_count": len(candidates)},
    })
    monkeypatch.setattr(analyzer, "analyze_swing", analyze)
    monkeypatch.setattr(backtest, "record_recommendation", record)
    monkeypatch.setattr(backtest, "get_recommendations_by_date", lambda _date: run.recorded)
    for name in ("record_v3_shadow_data_unavailable", "record_v3_shadow_screen", "record_v3_shadow_selected"):
        monkeypatch.setattr(v3_shadow_tracker, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(jobs, "send_message_ok", send)
    monkeypatch.setattr(sender, "send_error_alert", lambda *args: run.errors.append(args) or True)
    run.call = lambda: asyncio.run(jobs.job_swing_recommendation(None))
    return run


def test_all_required_delivery_and_storage_precede_completion(delivery):
    assert delivery.call() is True
    assert state.load_job_state()["job_swing_recommendation"].startswith("2026-10-16")
    assert "swing_recommendation_progress" not in state.load_job_state()
    assert len(state.load_daily_recommendations()["2026-10-16"]["items"]) == 2
    assert jobs._swing_reco_running is False
    assert not any("추천 후 오류 요약" in text for text in delivery.sent)
    sent = list(delivery.sent)
    assert delivery.call() is True
    assert delivery.sent == sent


def test_names_show_actual_collection_window_and_keep_it_on_retry(delivery):
    for item in delivery.stocks:
        item.update(candidate_collection_started_at="2026-10-16T15:00:02+09:00",
                    candidate_collection_completed_at="2026-10-16T15:00:21+09:00")
    delivery.fail = lambda text: "진입 기준가" in text and "시험둘" in text
    assert delivery.call() is False
    names = next(text for text in delivery.sent if "오늘 추천:" in text)
    assert "15:00:02~15:00:21 (한국시간)" in names
    delivery.fail = None
    assert delivery.call() is True
    assert delivery.sent.count(names) == 1


def test_invalid_progress_shape_preserves_file_and_does_not_send(delivery):
    state._JOB_STATE_PATH.write_text('{"swing_recommendation_progress": [1]}', encoding="utf-8")
    before = state._JOB_STATE_PATH.read_bytes()
    assert delivery.call() is False
    assert state._JOB_STATE_PATH.read_bytes() == before
    assert not delivery.sent and delivery.errors


def test_filter_audit_saves_new_day_without_reading_old_history(monkeypatch, tmp_path):
    path = tmp_path / "filter_audit.json"
    path.write_text("do not load or rewrite", encoding="utf-8")
    monkeypatch.setattr(state, "_FILTER_AUDIT_PATH", path)
    now = jobs._KST.localize(datetime(2026, 10, 16, 15, 0))
    assert state.save_today_filter_audit({"scanned_count": 160}, now)
    assert path.read_text() == "do not load or rewrite"
    assert (tmp_path / "filter_audit" / "2026-10-16.json").exists()


def test_partial_delivery_resumes_without_reselect_or_repeated_success(delivery):
    delivery.fail = lambda text: "진입 기준가" in text and "시험둘" in text
    assert delivery.call() is False
    assert "job_swing_recommendation" not in state.load_job_state()
    assert [s["stock_code"] for s in state.load_daily_recommendations()["2026-10-16"]["items"]] == ["000001", "000002"]
    assert sum("오늘 추천:" in s for s in delivery.sent) == 1
    state._SESSION_JOB_STATE.clear()  # 재시작해도 같은 선정·가격·메시지 유지
    delivery.stocks = [{"stock_code": "999999", "name": "바뀐후보", "current_price": 1}]
    delivery.fail = None
    assert delivery.call() is True
    assert delivery.collected == 1
    assert delivery.analyzed == ["000001", "000002"]
    assert [row[0] for row in delivery.recorded] == ["000001", "000002"]
    assert sum("진입 기준가" in s and "시험하나" in s for s in delivery.sent) == 1
    assert sum("진입 기준가" in s and "시험둘" in s for s in delivery.sent) == 2


def test_json_save_failure_retries_storage_without_repeating_dm(delivery, monkeypatch):
    real_save = jobs._save_today_recommendations
    monkeypatch.setattr(jobs, "_save_today_recommendations", lambda *args, **kwargs: False)
    assert delivery.call() is False
    assert "job_swing_recommendation" not in state.load_job_state()
    monkeypatch.setattr(jobs, "_save_today_recommendations", real_save)
    assert delivery.call() is True
    assert sum("진입 기준가" in s and "시험하나" in s for s in delivery.sent) == 1


def test_completion_save_failure_stays_retryable(delivery, monkeypatch):
    original = state._save_json

    def save(path, payload, label):
        return False if label == "추천 완료 기록" else original(path, payload, label)

    monkeypatch.setattr(state, "_save_json", save)
    assert delivery.call() is False
    assert "job_swing_recommendation" not in state.load_job_state()
    sent = list(delivery.sent)
    monkeypatch.setattr(state, "_save_json", original)
    assert delivery.call() is True
    assert delivery.sent[:len(sent)] == sent
    assert len(delivery.sent) == len(sent) + 1
    assert "추천 후 오류 요약" in delivery.sent[-1]


@pytest.mark.parametrize("failure", ["start", "collection", "screen", "database", "price"])
def test_failure_never_marks_complete_and_releases_guard(delivery, monkeypatch, failure):
    def boom(*args, **kwargs):
        raise RuntimeError("test failure")

    if failure == "start":
        monkeypatch.setattr(jobs, "send_message_ok", boom)
    elif failure == "collection":
        monkeypatch.setattr(theme_mapper, "get_broad_swing_candidates", boom)
    elif failure == "screen":
        monkeypatch.setattr(screener, "screen_stocks", boom)
    elif failure == "database":
        monkeypatch.setattr(backtest, "record_recommendation", lambda *args, **kwargs: False)
    else:
        delivery.stocks[0]["current_price"] = 0
    assert delivery.call() is False
    assert "job_swing_recommendation" not in state.load_job_state()
    assert jobs._swing_reco_running is False
    assert delivery.errors


def test_missing_candidates_does_not_repeat_start_or_empty_alert(delivery, monkeypatch):
    monkeypatch.setattr(theme_mapper, "get_broad_swing_candidates", lambda **kwargs: [])
    assert delivery.call() is False
    sent = list(delivery.sent)
    assert delivery.call() is False
    assert delivery.sent == sent
    assert "job_swing_recommendation" not in state.load_job_state()


def test_atomic_write_failure_preserves_original(delivery, monkeypatch):
    path = state._JOB_STATE_PATH
    assert state._save_json(path, {"original": 1}, "test")

    def fail_replace(*args):
        raise OSError("locked")

    monkeypatch.setattr(state.os, "replace", fail_replace)
    assert not state._save_json(path, {"original": 2}, "test")
    assert state._load_json(path, "test") == {"original": 1}
    assert list(path.parent.glob("*.tmp")) == []


def test_corrupt_original_is_not_overwritten(delivery):
    state._JOB_STATE_PATH.write_text("{broken", encoding="utf-8")
    assert delivery.call() is False
    assert state._JOB_STATE_PATH.read_text(encoding="utf-8") == "{broken"
    assert delivery.sent == []


def test_previous_day_progress_is_not_replayed(delivery):
    state.save_swing_progress({"rec_date": "2026-10-15", "selection": {"bad": "old"},
                               "issues": [{"reason": "체결강도 미수신", "codes": ["000001"]}]})
    assert delivery.call() is True
    assert delivery.collected == 1
    assert len(state.load_daily_recommendations()["2026-10-16"]["items"]) == 2


def test_data_ai_and_storage_errors_are_reported_once_after_recommendations(delivery, monkeypatch):
    import logging
    def collect(**kwargs):
        delivery.collected += 1
        sender.record_recommendation_issue("후보 자료", "체결강도 미수신", target="제외종목(000003)",
                                           handling="해당 종목은 이번 후보에서 제외")
        logging.getLogger("sori.stock.data").warning("DO_NOT_COPY_PRIVATE_RESPONSE")
        return deepcopy(delivery.stocks)
    async def analyze(stock):
        stock["ai_explanation_issue_labels"] = ["AI 응답 없음"]
        return "계산된 자료로 설명합니다."
    def shadow(*args, **kwargs):
        raise OSError("DO_NOT_COPY_PRIVATE_STORAGE_ERROR")
    monkeypatch.setattr(theme_mapper, "get_broad_swing_candidates", collect)
    monkeypatch.setattr(analyzer, "analyze_swing", analyze)
    monkeypatch.setattr(v3_shadow_tracker, "record_v3_shadow_screen", shadow)
    # 일반 오류 전송도 실제 수집기로 확인한다. 실제 네트워크 전송은 막는다.
    monkeypatch.setattr(sender, "send_error_alert", _real_error_alert)
    monkeypatch.setattr(sender, "send_message", lambda text: pytest.fail("추천 전 개별 오류 DM 금지"))
    assert delivery.call() is True
    summaries = [text for text in delivery.sent if "추천 후 오류 요약" in text]
    assert len(summaries) == 1 and delivery.sent[-1] == summaries[0]
    assert "체결강도 미수신" in summaries[0] and "AI 응답 없음" in summaries[0]
    assert "DO_NOT_COPY" not in summaries[0]
    assert all("진입 기준가" in text for text in delivery.sent[1:-1])
    assert len(state.load_daily_recommendations()["2026-10-16"]["items"]) == 2
    sent = list(delivery.sent)
    assert delivery.call() is True and delivery.sent == sent


def test_summary_send_failure_retries_only_summary_after_restart(delivery, monkeypatch):
    def collect(**kwargs):
        delivery.collected += 1
        sender.record_recommendation_issue("차트 자료", "차트 조회 재시도 발생")
        return deepcopy(delivery.stocks)
    monkeypatch.setattr(theme_mapper, "get_broad_swing_candidates", collect)
    delivery.fail = lambda text: "추천 후 오류 요약" in text
    assert delivery.call() is False
    assert "job_swing_recommendation" not in state.load_job_state()
    progress = state.load_swing_progress("2026-10-16")
    assert progress["issues"] and progress["messages"]["issue_summary"]["sent"] == 0
    state._SESSION_JOB_STATE.clear()
    delivery.fail = None
    assert delivery.call() is True
    assert delivery.collected == 1
    assert sum("오늘 추천:" in text for text in delivery.sent) == 1
    assert sum("진입 기준가" in text for text in delivery.sent) == 2
    assert sum("추천 후 오류 요약" in text for text in delivery.sent) == 2


def test_successful_summary_is_not_repeated_when_only_completion_storage_failed(delivery, monkeypatch):
    def collect(**kwargs):
        sender.record_recommendation_issue("후보 자료", "일부 시세 미수신")
        return deepcopy(delivery.stocks)
    monkeypatch.setattr(theme_mapper, "get_broad_swing_candidates", collect)
    original = state._save_json
    monkeypatch.setattr(state, "_save_json", lambda path, payload, label:
                        False if label == "추천 완료 기록" else original(path, payload, label))
    assert delivery.call() is False
    sent = list(delivery.sent)
    monkeypatch.setattr(state, "_save_json", original)
    assert delivery.call() is True and delivery.sent == sent


def test_missing_strength_stock_stays_excluded_for_same_day_recovery(delivery, monkeypatch):
    def collect(**kwargs):
        delivery.collected += 1
        if delivery.collected == 1:
            sender.record_recommendation_issue("후보 자료", "체결강도 미수신", code="000002",
                                               target="시험둘(000002)", handling="해당 종목은 이번 후보에서 제외")
            raise RuntimeError("첫 후보 수집 도중 오류")
        return deepcopy(delivery.stocks)
    monkeypatch.setattr(theme_mapper, "get_broad_swing_candidates", collect)
    assert delivery.call() is False
    state._SESSION_JOB_STATE.clear()
    assert delivery.call() is True
    items = state.load_daily_recommendations()["2026-10-16"]["items"]
    assert [item["stock_code"] for item in items] == ["000001"]
    assert "시험둘(000002)" in delivery.sent[-1]
