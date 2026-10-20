import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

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
def reset_kiwoom_state(monkeypatch):
    old_interval = kw._MIN_CALL_INTERVAL
    old_last = kw._last_call_ts
    old_failure_count = kw._circuit_failure_count
    old_last_failure = kw._circuit_last_failure
    old_open = kw._circuit_open

    monkeypatch.setattr(kw, "is_configured", lambda: True)
    monkeypatch.setattr(kw, "get_token", lambda: "TEST_TOKEN")
    kw._MIN_CALL_INTERVAL = 0.0
    kw._last_call_ts = 0.0
    kw._circuit_failure_count = 0
    kw._circuit_last_failure = 0.0
    kw._circuit_open = False
    yield
    kw._MIN_CALL_INTERVAL = old_interval
    kw._last_call_ts = old_last
    kw._circuit_failure_count = old_failure_count
    kw._circuit_last_failure = old_last_failure
    kw._circuit_open = old_open


def test_call_serializes_concurrent_requests(monkeypatch):
    calls = []
    calls_lock = threading.Lock()
    kw._MIN_CALL_INTERVAL = 0.025

    def fake_post(*args, **kwargs):
        with calls_lock:
            calls.append(time.monotonic())
        time.sleep(0.002)
        return _FakeResponse()

    monkeypatch.setattr(kw.requests, "post", fake_post)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: kw._call("kaTEST", "/api/test", {}), range(4)))

    deltas = [b - a for a, b in zip(calls, calls[1:])]
    assert len(calls) == 4
    assert min(deltas) >= kw._MIN_CALL_INTERVAL * 0.75


def test_call_raises_when_429_retries_are_exhausted(monkeypatch):
    attempts = 0

    def fake_post(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        return _FakeResponse(status_code=429, headers={"Retry-After": "0"})

    monkeypatch.setattr(kw.requests, "post", fake_post)
    monkeypatch.setattr(kw._time, "sleep", lambda seconds: None)

    with pytest.raises(RuntimeError, match="429 Rate Limit"):
        kw._call("kaTEST", "/api/test", {})

    assert attempts == 5
