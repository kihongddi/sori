"""키움 일시 네트워크 오류 시 Circuit / 장애 알림 스킵 및 재시도."""

import pytest
import requests

from stock import kiwoom_api as kw


class _FakeResponse:
    def __init__(self, status_code=200, body=None, headers=None):
        self.status_code = status_code
        self._body = body if body is not None else {"return_code": "0"}
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400 and self.status_code != 429:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return dict(self._body)


@pytest.fixture(autouse=True)
def reset_kiwoom_network(monkeypatch):
    monkeypatch.setattr(kw, "require_configured", lambda *a, **k: None)
    monkeypatch.setattr(kw, "get_token", lambda: "TEST_TOKEN")
    monkeypatch.setattr(kw._time, "sleep", lambda _s: None)
    kw._MIN_CALL_INTERVAL = 0.0
    kw._last_call_ts = 0.0
    kw._circuit_failure_count = 0
    kw._circuit_last_failure = 0.0
    kw._circuit_open = False
    yield


def test_transient_connection_error_skips_circuit_counter(monkeypatch):
    calls = {"n": 0}

    def fake_post(*a, **k):
        calls["n"] += 1
        raise requests.exceptions.ConnectionError("Failed to resolve 'api.kiwoom.com'")

    monkeypatch.setattr(kw.requests, "post", fake_post)

    with pytest.raises(requests.exceptions.ConnectionError):
        kw._call("ka10081", "/api/dostk/chart", {})

    assert calls["n"] == 3  # _requests_post_resilient
    assert kw._circuit_failure_count == 0
    assert kw._circuit_open is False


def test_resilient_post_retries_then_success(monkeypatch):
    calls = {"n": 0}

    def fake_post(*a, **k):
        calls["n"] += 1
        if calls["n"] < 3:
            raise requests.exceptions.ConnectionError("temporary")
        return _FakeResponse()

    monkeypatch.setattr(kw.requests, "post", fake_post)

    body = kw._call("kaTEST", "/api/test", {})
    assert body.get("return_code") == "0"
    assert calls["n"] == 3


def test_is_transient_network_error_detects_name_resolution_chain():
    inner = OSError(11001, "getaddrinfo failed")
    outer = requests.exceptions.ConnectionError(inner)
    assert kw._is_transient_network_error(outer) is True
