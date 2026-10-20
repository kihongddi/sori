from datetime import date, datetime

import pytest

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
    monkeypatch.setattr(toss_api, "_RATE_STATE", {})


def _order_row(order_id):
    return {
        "orderId": order_id, "symbol": "005930", "side": "BUY",
        "execution": {"filledQuantity": "1", "averageFilledPrice": "72000",
                      "filledAt": "2026-06-12T15:01:00+09:00"},
    }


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
    assert sleeps == pytest.approx([0.25], abs=0.01)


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
                {"result": {"orders": [_order_row("b")], "nextCursor": None, "hasNext": False}},
            )
        return _Resp(
            200,
            {"result": {"orders": [_order_row("a")], "nextCursor": "n2", "hasNext": True}},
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


@pytest.mark.parametrize("code", ["token-revoked", "expired-token", "invalid-token"])
def test_rejected_token_is_refreshed_once(monkeypatch, code):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api, "_ACCESS_TOKEN", "old-token")
    monkeypatch.setattr(toss_api, "_TOKEN_EXPIRES_AT", 9999999999.0)
    tokens = []
    issues = []

    def request(_method, _url, **kwargs):
        tokens.append(kwargs["headers"]["Authorization"])
        if len(tokens) == 1:
            return _Resp(401, {"error": {"code": code}})
        return _Resp(200, {"result": []})

    monkeypatch.setattr(toss_api.requests, "request", request)
    monkeypatch.setattr(toss_api.requests, "post", lambda *a, **kw: issues.append(1) or _Resp(
        200, {"access_token": "new-token", "expires_in": 86400}
    ))
    assert toss_api.get_prices("005930") == []
    assert tokens == ["Bearer old-token", "Bearer new-token"]
    assert len(issues) == 1


def test_concurrent_rejection_reuses_already_replaced_token(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api, "_ACCESS_TOKEN", "already-refreshed")
    monkeypatch.setattr(toss_api, "_TOKEN_EXPIRES_AT", 9999999999.0)
    monkeypatch.setattr(toss_api.requests, "post", lambda *a, **kw: pytest.fail("중복 토큰 발급"))
    assert toss_api.get_access_token(force_refresh=True, rejected_token="old-token") == "already-refreshed"


def test_oauth_error_and_official_request_id_are_parsed():
    error = toss_api._parse_error(_Resp(403, headers={"referenceId": "request-123"}), {
        "error": "access_denied", "error_description": "IP address not allowed"
    })
    assert error.code == "access_denied"
    assert error.request_id == "request-123"
    assert "IP address not allowed" in str(error)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_trading_requests_are_blocked_before_auth_or_network(monkeypatch, method):
    monkeypatch.setattr(toss_api, "get_access_token", lambda **kw: pytest.fail("주문용 인증 금지"))
    monkeypatch.setattr(toss_api.requests, "request", lambda *a, **kw: pytest.fail("주문 전송 금지"))
    with pytest.raises(toss_api.TossApiError, match="read-only"):
        toss_api._request(method, "/api/v1/orders")


@pytest.mark.parametrize("body", [None, {}, [], {"error": {"code": "internal-error"}}, {"result": None}])
def test_malformed_success_cannot_become_empty_history(monkeypatch, body):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api, "get_access_token", lambda **kw: "token")
    monkeypatch.setattr(toss_api.requests, "request", lambda *a, **kw: _Resp(200, body))
    with pytest.raises(toss_api.TossApiError, match="valid result"):
        toss_api.get_closed_orders()


@pytest.mark.parametrize("page", [
    {}, {"orders": []}, {"orders": None, "hasNext": False, "nextCursor": None},
    {"orders": [None], "hasNext": False, "nextCursor": None},
    {"orders": [], "hasNext": "false", "nextCursor": None},
    {"orders": [], "hasNext": True, "nextCursor": None},
])
def test_incomplete_history_raises(monkeypatch, page):
    monkeypatch.setattr(toss_api, "_request", lambda *a, **kw: page)
    with pytest.raises(toss_api.TossApiError):
        toss_api.get_closed_orders()


def test_repeating_order_cursor_raises_instead_of_returning_partial_history(monkeypatch):
    monkeypatch.setattr(toss_api, "get_orders", lambda **kw: {
        "orders": [_order_row("a")], "hasNext": True, "nextCursor": "same"
    })
    with pytest.raises(toss_api.TossApiError, match="did not advance"):
        toss_api.get_closed_orders()


@pytest.mark.parametrize("get_rows", [toss_api.get_prices, toss_api.get_stocks])
def test_symbol_queries_are_normalized_deduplicated_and_batched(monkeypatch, get_rows):
    batches = []

    def request(_method, _path, *, params):
        symbols = params["symbols"].split(",")
        batches.append(symbols)
        return [{"symbol": code} for code in symbols]

    monkeypatch.setattr(toss_api, "_request", request)
    codes = [f"{i:06d}" for i in range(201)]
    rows = get_rows(",".join(codes + ["000001_AL", ""]))
    assert [len(batch) for batch in batches] == [200, 1]
    assert [row["symbol"] for row in rows] == codes


def test_official_price_without_change_is_unknown(monkeypatch):
    monkeypatch.setattr(toss_api, "get_prices", lambda _: [{
        "symbol": "005930", "lastPrice": "72000", "currency": "KRW", "timestamp": None
    }])
    result = toss_api.get_current_price("005930")
    assert result["price"] == 72000
    assert result["change"] is None
    assert result["change_pct"] is None


def test_rate_limit_uses_server_seconds_and_separate_groups(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(toss_api.random, "uniform", lambda *a: 0.0)
    sleeps = []
    monkeypatch.setattr(toss_api.time, "sleep", sleeps.append)
    toss_api._record_rate_limit("/api/v1/prices", _Resp(429, headers={"Retry-After": "15"}), 0)
    toss_api._wait_for_rate_limit("/api/v1/candles")
    assert sleeps == []
    toss_api._wait_for_rate_limit("/api/v1/orderbook")
    assert sleeps == [15.0]


def test_success_headers_slow_next_request_in_same_group(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api.time, "monotonic", lambda: 100.0)
    sleeps = []
    monkeypatch.setattr(toss_api.time, "sleep", sleeps.append)
    toss_api._record_rate_limit("/api/v1/orders", _Resp(headers={
        "X-RateLimit-Limit": "5", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "0.7"
    }), 0)
    toss_api._wait_for_rate_limit("/api/v1/orders/detail")
    assert sleeps == pytest.approx([0.7])


def test_long_cooldown_defers_without_early_retry(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(toss_api.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(toss_api.random, "uniform", lambda *a: 0.0)
    monkeypatch.setattr(toss_api.time, "sleep", lambda _: pytest.fail("긴 블로킹 대기 금지"))
    toss_api._record_rate_limit("/api/v1/orders", _Resp(429, headers={"Retry-After": "120"}), 0)
    with pytest.raises(toss_api.TossApiError, match="cooldown"):
        toss_api._wait_for_rate_limit("/api/v1/orders/detail")


def test_repeating_candle_cursor_raises(monkeypatch):
    monkeypatch.setattr(toss_api, "get_candles", lambda *a, **kw: {
        "candles": [{"timestamp": "2026-06-12T09:01:00+09:00"}],
        "nextBefore": "2026-06-12T09:01:00+09:00"
    })
    with pytest.raises(toss_api.TossApiError, match="repeated"):
        toss_api.get_minute_chart_for_date("005930", date(2026, 6, 12))


@pytest.mark.parametrize("execution", [
    None, {}, {"filledQuantity": "NaN"}, {"filledQuantity": "-1"},
    {"filledQuantity": "1", "averageFilledPrice": "72000", "filledAt": None},
    {"filledQuantity": "1", "averageFilledPrice": "0", "filledAt": "2026-06-12T15:00:00+09:00"},
])
def test_invalid_execution_cannot_silently_drop_a_trade(monkeypatch, execution):
    row = {**_order_row("a"), "execution": execution}
    monkeypatch.setattr(toss_api, "_request", lambda *a, **kw: {
        "orders": [row], "hasNext": False, "nextCursor": None
    })
    with pytest.raises(toss_api.TossApiError):
        toss_api.get_closed_orders()
