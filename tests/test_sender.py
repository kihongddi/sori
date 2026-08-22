from telegram_bot import sender


class _Resp:
    def __init__(self, status_code: int, text: str):
        self.status_code = status_code
        self.text = text


def test_send_message_ok_plain_fallback_on_html_parse_error(monkeypatch):
    calls = []

    def fake_post(url, *, json, timeout):
        calls.append(json)
        if len(calls) == 1:
            return _Resp(
                400,
                'Bad Request: can\'t parse entities: Unsupported start tag "" at byte offset 12',
            )
        return _Resp(200, '{"ok":true}')

    monkeypatch.setattr(sender.requests, "post", fake_post)

    ok = sender.send_message_ok("<b>추천</b>\nAI 판단: <위험>은 짧게 대응")

    assert ok is True
    assert len(calls) == 2
    assert calls[1]["text"] == "추천\nAI 판단: &lt;위험&gt;은 짧게 대응"
    assert calls[1]["parse_mode"] == "HTML"


def test_plain_text_from_html_removes_known_tags_but_keeps_unknown_angles():
    out = sender._plain_text_from_html("<b>제목</b> 종목<A> &amp; <위험>")

    assert out == "제목 종목&lt;A&gt; &amp; &lt;위험&gt;"


def test_split_message_keeps_long_korean_text_ordered():
    text = "긴 문장입니다. " * 900

    chunks = sender._split_message(text)

    assert len(chunks) > 1
    assert all(len(c) <= sender.SAFE_CHUNK_LEN for c in chunks)
    assert "".join(chunks) == text


def test_splitter_avoids_entity_boundary_when_forced():
    text = ("A" * (sender.SAFE_CHUNK_LEN - 3)) + "&amp;" + ("B" * 100)

    chunks = sender._split_message(text)

    assert "".join(chunks) == text
    assert not any(c.endswith("&") or c.endswith("&a") or c.endswith("&am") for c in chunks)


def test_split_and_balance_html_keeps_chunks_under_telegram_limit():
    text = "<b>" + ("추천 종목 복기입니다. " * 900) + "</b>"

    chunks = sender.split_and_balance_html(text)

    assert len(chunks) > 1
    assert all(len(c) <= sender.MAX_LEN for c in chunks)


def test_send_message_blocks_question_mark_mojibake(monkeypatch):
    calls = []

    def fake_post(url, *, json, timeout):
        calls.append(json)
        return _Resp(200, '{"ok":true}')

    monkeypatch.setattr(sender.requests, "post", fake_post)

    ok = sender.send_message_ok("????? ?? ??: ??\n• ??? 17,680?? MA20(17,670?) ??")

    assert ok is False
    assert calls == []


def test_send_message_allows_normal_questions(monkeypatch):
    calls = []

    def fake_post(url, *, json, timeout):
        calls.append(json)
        return _Resp(200, '{"ok":true}')

    monkeypatch.setattr(sender.requests, "post", fake_post)

    ok = sender.send_message_ok("이 가격에서 진입해도 될까요? 손절은 어디인가요?")

    assert ok is True
    assert len(calls) == 1


def test_send_message_blocks_model_special_tokens(monkeypatch):
    calls = []

    def fake_post(url, *, json, timeout):
        calls.append(json)
        return _Resp(200, '{"ok":true}')

    monkeypatch.setattr(sender.requests, "post", fake_post)

    ok = sender.send_message_ok(
        "오버나이트 진입 판단: 매수 적합\n"
        "• 이동평균선&lt;pad&gt;&lt;pad&gt; de 정배열 상태에서 MACD 골든크 de"
    )

    assert ok is False
    assert calls == []


def test_send_message_blocks_repeated_decoder_artifacts(monkeypatch):
    calls = []

    def fake_post(url, *, json, timeout):
        calls.append(json)
        return _Resp(200, '{"ok":true}')

    monkeypatch.setattr(sender.requests, "post", fake_post)

    ok = sender.send_message_ok("이동평균선 de 정배열 상태에서 de MACD de 골든크로스 de 조건입니다.")

    assert ok is False
    assert calls == []


def test_send_message_blocks_prompt_draft_leak(monkeypatch):
    calls = []

    def fake_post(url, *, json, timeout):
        calls.append(json)
        return _Resp(200, '{"ok":true}')

    monkeypatch.setattr(sender.requests, "post", fake_post)

    ok = sender.send_message_ok(
        "[위험 1/1] 현대건설\n"
        "Structure: We must keep each section 2-3 sentences. Let's outline the full report."
    )

    assert ok is False
    assert calls == []


def test_send_message_blocks_additional_live_prompt_draft_phrases(monkeypatch):
    monkeypatch.setattr(
        sender.requests,
        "post",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not send")),
    )

    samples = [
        "Thus start: 오버나이트 진입 판단: 보류. 핵심 근거를 요약한다.",
        'First line: "오버나이트 진입 판단: 매수 적합". Need justification: use technical data.',
        "Then maybe a paragraph about theme momentum. We'll write the full report.",
    ]

    assert all(sender.send_message_ok(sample) is False for sample in samples)


def _reset_alert_state():
    sender._error_last_sent.clear()
    sender._error_events.clear()
    sender._status_last_sent.clear()


def test_granular_errors_are_log_only_until_group_repeats(monkeypatch):
    _reset_alert_state()
    sent = []
    now = [100.0]
    monkeypatch.setattr(sender.time, "time", lambda: now[0])
    monkeypatch.setattr(sender, "send_message", lambda text: sent.append(text) or True)

    assert sender.send_error_alert("screener 키움 enrich 실패 (000001)", RuntimeError("HTTP 500"), "Traceback English") is False
    now[0] += 1
    assert sender.send_error_alert("screener 실시간 스냅샷 실패 (000002)", ValueError("bad token"), "secret traceback") is False
    now[0] += 1
    assert sender.send_error_alert("data.get_ohlcv 최종 실패 (000003)", TimeoutError("timed out")) is True

    assert len(sent) == 1
    assert sent[0] == "⚠️ <b>[일부 기능 제한]</b> 시세·종목 자료 조회 기능이 반복 실패해 오늘 자료가 일부 빠질 수 있습니다."
    assert "RuntimeError" not in sent[0]
    assert "Traceback" not in sent[0]
    assert "screener" not in sent[0]


def test_job_failure_is_immediate_short_korean_dm(monkeypatch):
    _reset_alert_state()
    sent = []
    monkeypatch.setattr(sender.time, "time", lambda: 200.0)
    monkeypatch.setattr(sender, "send_message", lambda text: sent.append(text) or True)

    assert sender.send_error_alert(
        "15:00 오버나이트 추천 오류",
        RuntimeError("Structure: We must expose nothing"),
        "Traceback (most recent call last)",
    ) is True

    assert sent == ["⚠️ <b>[작업 실패]</b> 15시 추천 생성 작업을 완료하지 못했습니다. 다음 실행 전 확인이 필요합니다."]
    assert all("Structure" not in text and "Traceback" not in text for text in sent)


def test_error_group_uses_six_hour_cooldown(monkeypatch):
    _reset_alert_state()
    sent = []
    now = [300.0]
    monkeypatch.setattr(sender.time, "time", lambda: now[0])
    monkeypatch.setattr(sender, "send_message", lambda text: sent.append(text) or True)

    for index in range(3):
        assert sender.send_error_alert(f"news_db.save_news 실패 {index}", RuntimeError("db")) is (index == 2)
        now[0] += 1
    for index in range(3, 6):
        assert sender.send_error_alert(f"news_db.save_news 실패 {index}", RuntimeError("db")) is False
        now[0] += 1

    assert len(sent) == 1


def test_diagnostic_status_alert_is_log_only_by_default(monkeypatch):
    _reset_alert_state()
    monkeypatch.delenv("SORI_TELEGRAM_DIAGNOSTIC_ALERTS", raising=False)
    monkeypatch.setattr(
        sender,
        "send_message",
        lambda _text: (_ for _ in ()).throw(AssertionError("must stay log-only")),
    )

    assert sender.send_status_alert("digest_schema_mismatch", "영문 개발 상태") is False


def test_diagnostic_status_alert_can_be_temporarily_enabled(monkeypatch):
    _reset_alert_state()
    sent = []
    monkeypatch.setenv("SORI_TELEGRAM_DIAGNOSTIC_ALERTS", "1")
    monkeypatch.setattr(sender.time, "time", lambda: 400.0)
    monkeypatch.setattr(sender, "send_message", lambda text: sent.append(text) or True)

    assert sender.send_status_alert("digest_schema_mismatch", "한국어 진단") is True
    assert sent == ["한국어 진단"]
