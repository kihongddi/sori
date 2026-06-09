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
