from datetime import date, datetime

from stock import toss_api


class _Resp:
    def __init__(self, status_code=200, body=None, headers=None, text=""):
        self.status_code = status_code
        self._body = body if body is not None else {}
        self.headers = headers or {}
        self.text = text
        self.reason = "reason"

    def json(self):
        return self._body


def _configure(monkeypatch):
    monkeypatch.setattr(toss_api, "TOSS_CLIENT_ID", "client")
    monkeypatch.setattr(toss_api, "TOSS_CLIENT_SECRET", "secret")
    monkeypatch.setattr(toss_api, "TOSS_ACCOUNT_SEQ", "1")
    monkeypatch.setattr(toss_api, "_ACCESS_TOKEN", None)
    monkeypatch.setattr(toss_api, "_TOKEN_EXPIRES_AT", 0.0)


def test_token_issue_and_cache(monkeypatch):
    _configure(monkeypatch)
    calls = []

    def fake_post(url, *, data, headers, timeout):
        calls.append((url, data, headers, timeout))
        return _Resp(200, {"access_token": "tok", "expires_in": 3600})

    monkeypatch.setattr(toss_api.requests, "post", fake_post)

    assert toss_api.get_access_token() == "tok"
    assert toss_api.get_access_token() == "tok"
    assert len(calls) == 1
    assert calls[0][1]["grant_type"] == "client_credentials"


def test_rate_limit_retry_uses_retry_after(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api, "_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(toss_api, "_TOKEN_EXPIRES_AT", 9999999999.0)
    sleeps = []
    calls = []

    def fake_request(method, url, params=None, json=None, headers=None, timeout=None):
        calls.append((method, url, params, headers))
        if len(calls) == 1:
            return _Resp(429, {"error": {"code": "rate-limit-exceeded", "message": "slow"}}, {"Retry-After": "0.1"})
        return _Resp(200, {"result": [{"symbol": "005930", "lastPrice": "72000", "currency": "KRW"}]})

    monkeypatch.setattr(toss_api.requests, "request", fake_request)
    monkeypatch.setattr(toss_api.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(toss_api.random, "uniform", lambda _low, _high: 0.0)

    rows = toss_api.get_prices("005930")

    assert rows[0]["lastPrice"] == "72000"
    assert len(calls) == 2
    assert sleeps == [0.25]


def test_account_header_is_sent_for_order_history(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api, "_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(toss_api, "_TOKEN_EXPIRES_AT", 9999999999.0)
    seen = {}

    def fake_request(method, url, params=None, json=None, headers=None, timeout=None):
        seen.update(headers or {})
        return _Resp(200, {"result": {"orders": [], "nextCursor": None, "hasNext": False}})

    monkeypatch.setattr(toss_api.requests, "request", fake_request)

    assert toss_api.get_open_orders() == []
    assert seen["Authorization"] == "Bearer tok"
    assert seen["X-Tossinvest-Account"] == "1"


def test_closed_orders_follow_cursor(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api, "_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(toss_api, "_TOKEN_EXPIRES_AT", 9999999999.0)
    seen_params = []

    def fake_request(method, url, params=None, json=None, headers=None, timeout=None):
        seen_params.append(dict(params or {}))
        if params.get("cursor"):
            return _Resp(
                200,
                {"result": {"orders": [{"orderId": "b"}], "nextCursor": None, "hasNext": False}},
            )
        return _Resp(
            200,
            {"result": {"orders": [{"orderId": "a"}], "nextCursor": "n2", "hasNext": True}},
        )

    monkeypatch.setattr(toss_api.requests, "request", fake_request)

    rows = toss_api.get_closed_orders(symbol="005930", from_date="2026-06-12", to_date="2026-06-12")

    assert [r["orderId"] for r in rows] == ["a", "b"]
    assert seen_params[0]["status"] == "CLOSED"
    assert seen_params[0]["symbol"] == "005930"
    assert seen_params[1]["cursor"] == "n2"


def test_order_detail_path_is_masked_for_logs():
    assert toss_api._mask_path("/api/v1/orders/abcdefghijklmnopqrstuvwxyz") == "/api/v1/orders/abcd...wxyz"
    assert toss_api._mask_path("/api/v1/orders") == "/api/v1/orders"


def test_current_price_normalizes_result(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        toss_api,
        "get_prices",
        lambda symbols: [{"symbol": "005930", "lastPrice": "72000", "previousClose": "70000", "currency": "KRW"}],
    )

    out = toss_api.get_current_price("005930")

    assert out["price"] == 72000
    assert out["change_pct"] == 2.86


def test_minute_chart_for_date_follows_toss_pages(monkeypatch):
    calls = []

    def fake_get_candles(symbol, *, interval, count, before, adjusted):
        calls.append(before)
        if len(calls) == 1:
            return {
                "candles": [
                    {
                        "timestamp": "2026-06-12T15:30:00.000+09:00",
                        "openPrice": "100",
                        "highPrice": "101",
                        "lowPrice": "99",
                        "closePrice": "100",
                        "volume": "7",
                    }
                ],
                "nextBefore": "2026-06-12T12:11:00.000+09:00",
            }
        return {
            "candles": [
                {
                    "timestamp": "2026-06-12T09:01:00.000+09:00",
                    "openPrice": "100",
                    "highPrice": "110",
                    "lowPrice": "98",
                    "closePrice": "105",
                    "volume": "12345",
                },
                {
                    "timestamp": "2026-06-11T15:30:00.000+09:00",
                    "openPrice": "1",
                    "highPrice": "1",
                    "lowPrice": "1",
                    "closePrice": "1",
                    "volume": "1",
                },
            ],
            "nextBefore": None,
        }

    monkeypatch.setattr(toss_api, "get_candles", fake_get_candles)

    rows = toss_api.get_minute_chart_for_date("005930", date(2026, 6, 12))

    assert isinstance(calls[0], datetime)
    assert calls[0].isoformat() == "2026-06-13T00:00:00+09:00"
    assert calls[1] == "2026-06-12T12:11:00.000+09:00"
    assert [r["time"] for r in rows] == [
        "2026-06-12T09:01:00.000+09:00",
        "2026-06-12T15:30:00.000+09:00",
    ]
    assert rows[0]["volume"] == 12345
