"""추천 작업의 오류만 안전하게 수집하고, 한 통으로 요약한다."""
import asyncio
import json
import logging
from contextvars import copy_context

import pytest
import requests

from scheduler import jobs
from telegram_bot import sender
from utils import ai_client


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("오류 요약 검사는 실제 연결을 사용하지 않습니다")
    for method in ("get", "post", "request"):
        monkeypatch.setattr(requests, method, blocked)


def test_logging_capture_keeps_location_but_never_the_original_error_body():
    issues = []
    scope = sender.begin_recommendation_issues(issues)
    try:
        logging.getLogger("sori.stock.data").warning("비공개 응답 %s", "DO_NOT_COPY_PRIVATE_BODY")
        try:
            raise ValueError("DO_NOT_COPY_PRIVATE_EXCEPTION")
        except ValueError:
            logging.getLogger("sori.stock.data").exception("비공개 작성 지침")
    finally:
        sender.end_recommendation_issues(scope)
    payload = json.dumps(issues, ensure_ascii=False)
    text = sender.format_recommendation_issues(issues, "2026-10-21")
    assert len(issues) == 2 and "test_recommendation_issues.py:" in text
    assert "ValueError" in payload
    assert "DO_NOT_COPY" not in payload + text and "작성 지침" not in payload + text


def test_duplicate_events_and_targets_are_merged_without_losing_distinct_stocks():
    issues = []
    scope = sender.begin_recommendation_issues(issues)
    try:
        for target in ("가(000001)", "가(000001)", "나(000002)"):
            sender.record_recommendation_issue("후보 자료", "체결강도 미수신", target=target,
                                               handling="해당 종목은 이번 후보에서 제외")
    finally:
        sender.end_recommendation_issues(scope)
    assert len(issues) == 1 and issues[0]["targets"] == ["가(000001)", "나(000002)"]
    text = sender.format_recommendation_issues(issues, "2026-10-21")
    assert "체결강도 미수신" in text and "후보에서 제외" in text


def test_summary_is_one_safe_chunk_and_full_list_remains_in_record():
    issues = [{"stage": "후보 자료", "reason": f"확인 {i}", "targets": ["시험<&>"*30],
               "location": "data.py:10", "handling": "후보 제외"} for i in range(300)]
    text = sender.format_recommendation_issues(issues, "2026-10-21")
    assert len(text) < sender.SAFE_CHUNK_LEN
    assert len(sender.split_and_balance_html(text)) == 1
    assert "나머지" in text and "&lt;&amp;&gt;" in text
    assert len(issues) == 300


def test_error_alert_is_queued_only_inside_recommendation_scope(monkeypatch):
    calls = []
    monkeypatch.setattr(sender, "send_message", lambda text: calls.append(text) or True)
    monkeypatch.setattr(sender, "_error_last_sent", {})
    monkeypatch.setattr(sender, "_error_pending", {})
    issues = []
    scope = sender.begin_recommendation_issues(issues)
    try:
        assert sender.send_error_alert("시세 조회", ValueError("DO_NOT_COPY"))
        assert not calls and issues
    finally:
        sender.end_recommendation_issues(scope)
    assert sender.send_error_alert("시세 조회", ValueError("DO_NOT_COPY"))
    assert len(calls) == 1 and "DO_NOT_COPY" not in calls[0]


def test_collector_reaches_worker_threads_and_is_removed_afterwards():
    issues = []
    parent = logging.getLogger("sori")
    before = list(parent.handlers)
    scope = sender.begin_recommendation_issues(issues)
    async def run():
        await jobs._run_sync(sender.record_recommendation_issue, "차트", "일봉 미수신")
    try:
        asyncio.run(run())
    finally:
        sender.end_recommendation_issues(scope)
    assert issues[0]["reason"] == "일봉 미수신"
    assert parent.handlers == before
    assert not sender.record_recommendation_issue("다른 작업", "수집 대상 아님")
    assert len(issues) == 1


def test_usage_database_alert_joins_summary_instead_of_sending_early(monkeypatch):
    calls = []
    monkeypatch.setattr(sender, "send_message", lambda text: calls.append(text) or True)
    monkeypatch.setattr(ai_client, "_usage_tracking_alerted", False)
    monkeypatch.setattr(ai_client, "_usage_tracking_available", True)
    monkeypatch.setattr(ai_client.time, "sleep", lambda _: None)
    def broken():
        raise OSError("DO_NOT_COPY")
    issues = []
    scope = sender.begin_recommendation_issues(issues)
    try:
        assert ai_client._safe_usage_call(broken) is None
    finally:
        sender.end_recommendation_issues(scope)
    assert not calls
    assert any(item["stage"] == "AI 사용량 장부" for item in issues)
    assert "DO_NOT_COPY" not in json.dumps(issues)


def test_empty_scope_does_not_create_a_summary():
    assert sender.format_recommendation_issues([], "2026-10-21") == ""


def test_finished_scope_is_not_reused_by_a_late_worker_context():
    issues = []
    scope = sender.begin_recommendation_issues(issues)
    context = copy_context()
    sender.end_recommendation_issues(scope)
    assert not context.run(sender.record_recommendation_issue, "차트", "늦게 끝난 작업")
    assert not issues


@pytest.mark.parametrize("issues", [None, ["bad"], [{"targets": "bad"}], [{"targets": [], "codes": 123}]])
def test_invalid_saved_issue_shape_does_not_install_a_logging_handler(issues):
    parent = logging.getLogger("sori")
    before = list(parent.handlers)
    with pytest.raises(ValueError, match="기록 형식"):
        sender.begin_recommendation_issues(issues)
    assert parent.handlers == before
