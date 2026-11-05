from __future__ import annotations

import logging
import math
import random
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests

from config import (
    TOSS_ACCOUNT_SEQ,
    TOSS_API_BASE_URL,
    TOSS_CLIENT_ID,
    TOSS_CLIENT_SECRET,
)

logger = logging.getLogger("sori.stock.toss_api")

_TOKEN_LOCK = threading.Lock()
_ACCESS_TOKEN: str | None = None
_TOKEN_EXPIRES_AT = 0.0
_ACCOUNT_SEQ_CACHE: str | None = None
_KST = ZoneInfo("Asia/Seoul")
_RATE_LOCK = threading.Lock()
_RATE_STATE: dict[str, tuple[float, float]] = {}
_RATE_REQUEST_LOCKS: dict[str, Any] = {}


class TossApiError(RuntimeError):
    """Toss Open API error with parsed envelope fields."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "",
        request_id: str = "",
        data: Any = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.request_id = request_id
        self.data = data


def _mask(value: object) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "<masked>"
    return f"{text[:4]}...{text[-4:]}"


def _mask_path(path: str) -> str:
    text = str(path or "")
    prefix = "/api/v1/orders/"
    if text.startswith(prefix):
        tail = text[len(prefix):]
        if "/" not in tail and tail:
            return f"{prefix}{_mask(tail)}"
    return text


def _base_url() -> str:
    return str(TOSS_API_BASE_URL or "https://openapi.tossinvest.com").rstrip("/")


def _norm_stk_cd(code: object) -> str:
    text = str(code or "").strip()
    if "_" in text:
        text = text.split("_", 1)[0]
    return text


def is_configured() -> bool:
    return bool(TOSS_CLIENT_ID and TOSS_CLIENT_SECRET)


def require_configured() -> None:
    if not is_configured():
        raise TossApiError("Toss API is not configured. Set TOSS_CLIENT_ID and TOSS_CLIENT_SECRET in .env.")


def _safe_float(value: object, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return default


def _parse_error(resp: requests.Response, body: Any = None) -> TossApiError:
    request_id = (resp.headers.get("X-Request-Id") or resp.headers.get("referenceId")
                  or resp.headers.get("x-amz-cf-id") or resp.headers.get("cf-ray") or "")
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        code = str(err.get("code") or "")
        msg = str(err.get("message") or code or resp.reason)
        request_id = str(err.get("requestId") or request_id)
        data = err.get("data")
    elif isinstance(err, str):
        code = err
        msg = str(body.get("error_description") or code)
        data = None
    else:
        code = ""
        msg = str(resp.reason or "Toss API request failed")
        data = None
    return TossApiError(
        f"Toss API error {resp.status_code} {code}: {msg}",
        status_code=resp.status_code,
        code=code,
        request_id=request_id,
        data=data,
    )


def _unwrap_result(payload: Any) -> Any:
    if isinstance(payload, dict) and "result" in payload and payload["result"] is not None and "error" not in payload:
        return payload.get("result")
    raise TossApiError("Toss API success response did not include a valid result.", code="invalid-response")


def _rate_group(path: str) -> str:
    """공식 한도는 개별 URL이 아닌 API 그룹 단위로 공유된다."""
    if path.startswith("/api/v1/orders"):
        return "ORDER_HISTORY"
    if path in {"/api/v1/buying-power", "/api/v1/sellable-quantity", "/api/v1/commissions"}:
        return "ORDER_INFO"
    if path in {"/api/v1/prices", "/api/v1/orderbook", "/api/v1/trades"}:
        return "MARKET_DATA"
    return path


def _wait_for_rate_limit(path: str) -> None:
    with _RATE_LOCK:
        group = _rate_group(path)
        deadline, interval = _RATE_STATE.get(group, (0.0, 0.0))
        now = time.monotonic()
        delay = max(0.0, deadline - now)
        if delay > 60:
            raise TossApiError("Toss API cooldown is active; retry this job later.", code="rate-limit-deferred")
        _RATE_STATE[group] = (max(now, deadline) + interval, interval)
    if delay:
        time.sleep(delay)


def _rate_request_lock(path: str):
    with _RATE_LOCK:
        return _RATE_REQUEST_LOCKS.setdefault(_rate_group(path), threading.Lock())


def _record_rate_limit(path: str, resp: requests.Response, attempt: int) -> None:
    """Reset은 Unix 시각이 아니라 다음 토큰 충전까지 남은 초다."""
    limit = _safe_float(resp.headers.get("X-RateLimit-Limit"))
    remaining = _safe_float(resp.headers.get("X-RateLimit-Remaining"), None)
    reset = _safe_float(resp.headers.get("X-RateLimit-Reset"))
    delay = reset if remaining == 0 and math.isfinite(reset) else 0.0
    if resp.status_code == 429:
        retry = _safe_float(resp.headers.get("Retry-After"), None)
        if retry is None or not math.isfinite(retry) or retry < 0:
            retry = reset if math.isfinite(reset) and reset > 0 else min(10.0, 2 ** attempt)
        delay = max(0.25, delay, retry) + random.uniform(0.05, 0.25)
    with _RATE_LOCK:
        group = _rate_group(path)
        deadline, interval = _RATE_STATE.get(group, (0.0, 0.0))
        if math.isfinite(limit) and limit > 0:
            interval = 1.0 / limit
        _RATE_STATE[group] = (max(deadline, time.monotonic() + max(delay, interval)), interval)


def get_access_token(*, force_refresh: bool = False, rejected_token: str | None = None) -> str:
    """Issue or reuse an OAuth2 Client Credentials access token."""
    require_configured()
    global _ACCESS_TOKEN, _TOKEN_EXPIRES_AT

    with _TOKEN_LOCK:
        now = time.time()
        if _ACCESS_TOKEN and now < (_TOKEN_EXPIRES_AT - 60) and (
            not force_refresh or (rejected_token is not None and _ACCESS_TOKEN != rejected_token)
        ):
            return _ACCESS_TOKEN

        _wait_for_rate_limit("/oauth2/token")
        resp = requests.post(
            f"{_base_url()}/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": TOSS_CLIENT_ID,
                "client_secret": TOSS_CLIENT_SECRET,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )
        _record_rate_limit("/oauth2/token", resp, 0)
        try:
            body = resp.json()
        except Exception:
            body = {}
        if resp.status_code != 200:
            raise _parse_error(resp, body)

        token = str(body.get("access_token") or "") if isinstance(body, dict) else ""
        if not token:
            raise TossApiError("Toss token response did not include access_token.")
        expires_in = _safe_int(body.get("expires_in"), 86400)
        _ACCESS_TOKEN = token
        _TOKEN_EXPIRES_AT = time.time() + max(60, expires_in)
        logger.info(
            "Toss access token issued (client=%s, expires_in=%ss)",
            _mask(TOSS_CLIENT_ID),
            expires_in,
        )
        return token


def _request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    account_required: bool = False,
    account_seq: str | None = None,
    timeout: float = 10.0,
    max_attempts: int = 3,
) -> Any:
    if method.upper() != "GET" or json_body is not None:
        raise TossApiError("SORI Toss API supports read-only GET requests.", code="read-only")
    require_configured()
    max_attempts = max(1, max_attempts)
    url = f"{_base_url()}{path}"
    params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}

    last_error: TossApiError | None = None
    for attempt in range(max(1, max_attempts)):
        token = get_access_token(force_refresh=False)
        headers = {"Authorization": f"Bearer {token}"}
        if account_required:
            seq = account_seq or get_account_seq()
            if not seq:
                raise TossApiError("Toss accountSeq is required for account/order API.")
            headers["X-Tossinvest-Account"] = str(seq)

        try:
            # 같은 그룹의 다른 스레드가 429 대기 갱신 전에 먼저 전송하지 않도록 한다.
            with _rate_request_lock(path):
                _wait_for_rate_limit(path)
                resp = requests.request(
                    method.upper(),
                    url,
                    params=params or None,
                    json=json_body,
                    headers=headers,
                    timeout=timeout,
                )
                _record_rate_limit(path, resp, attempt)
        except requests.RequestException as exc:
            if attempt < max_attempts - 1:
                wait_s = min(10.0, 2**attempt) + random.uniform(0.05, 0.25)
                logger.warning("Toss 통신 실패; %.2f초 후 재시도 (%s %s)", wait_s, method, _mask_path(path))
                time.sleep(wait_s)
                continue
            raise TossApiError(f"Toss API network error: {type(exc).__name__}") from exc
        try:
            body = resp.json()
        except Exception:
            body = None

        if 200 <= resp.status_code < 300:
            return _unwrap_result(body)

        err = _parse_error(resp, body)
        last_error = err
        if (resp.status_code == 401 and err.code in {"expired-token", "invalid-token", "token-revoked"}
                and attempt == 0 and attempt < max_attempts - 1):
            get_access_token(force_refresh=True, rejected_token=token)
            continue
        if resp.status_code == 429 and attempt < max_attempts - 1:
            logger.warning("Toss rate limit; waiting for server cooldown (%s %s)", method, _mask_path(path))
            continue
        if resp.status_code >= 500 and attempt < max_attempts - 1:
            wait_s = min(10.0, 2**attempt) + random.uniform(0.05, 0.25)
            logger.warning("Toss 서버 오류 %s; %.2f초 후 재시도", resp.status_code, wait_s)
            time.sleep(wait_s)
            continue
        break

    raise last_error or TossApiError(f"Toss API request failed: {method} {path}")


def get_accounts() -> list[dict]:
    result = _request("GET", "/api/v1/accounts")
    if isinstance(result, list):
        return [x for x in result if isinstance(x, dict)]
    return []


def get_account_seq() -> str:
    global _ACCOUNT_SEQ_CACHE
    if TOSS_ACCOUNT_SEQ:
        return str(TOSS_ACCOUNT_SEQ)
    if _ACCOUNT_SEQ_CACHE:
        return _ACCOUNT_SEQ_CACHE
    accounts = get_accounts()
    if not accounts:
        raise TossApiError("No Toss account was returned by /api/v1/accounts.")
    seq = str(accounts[0].get("accountSeq") or accounts[0].get("seq") or accounts[0].get("id") or "")
    if not seq:
        raise TossApiError("Toss accounts response did not include accountSeq.")
    _ACCOUNT_SEQ_CACHE = seq
    logger.info("Toss account selected: %s", _mask(seq))
    return seq


def _get_symbol_batches(path: str, symbols: str | list[str]) -> list[dict]:
    values = symbols.split(",") if isinstance(symbols, str) else symbols
    codes = list(dict.fromkeys(_norm_stk_cd(s) for s in values if str(s).strip()))
    rows: list[dict] = []
    for offset in range(0, len(codes), 200):
        result = _request("GET", path, params={"symbols": ",".join(codes[offset:offset + 200])})
        if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
            raise TossApiError("Toss symbol response must be an array.", code="invalid-response")
        rows.extend(result)
    return rows


def get_stocks(symbols: str | list[str]) -> list[dict]:
    return _get_symbol_batches("/api/v1/stocks", symbols)


def get_stock_info(symbol: str) -> dict:
    rows = get_stocks(_norm_stk_cd(symbol) or symbol)
    return rows[0] if rows else {}


def code_to_name(symbol: str) -> str:
    info = get_stock_info(symbol)
    return str(info.get("name") or info.get("stockName") or info.get("symbol") or _norm_stk_cd(symbol) or symbol)


def get_prices(symbols: str | list[str]) -> list[dict]:
    return _get_symbol_batches("/api/v1/prices", symbols)


def get_current_price(symbol: str) -> dict:
    code = _norm_stk_cd(symbol) or symbol
    rows = get_prices(code)
    row = rows[0] if rows else {}
    if not row:
        return {}
    price = _safe_float(row.get("lastPrice") or row.get("price"))
    prev = _safe_float(row.get("previousClose") or row.get("basePrice"))
    # 공식 PriceResponse에는 전일 대비 값이 없다. 미제공을 보합(0)으로 만들지 않는다.
    change = _safe_float(row.get("change", row.get("priceChange")), None)
    change_pct = row.get("changeRate", row.get("changePct", row.get("fluctuationsRatio")))
    if change_pct is None and prev > 0 and price > 0:
        change_pct = round((price - prev) / prev * 100, 2)
    return {
        "price": int(price) if price > 0 and price.is_integer() else price or None,
        "change": int(change) if change and float(change).is_integer() else change,
        "change_pct": _safe_float(change_pct, None),
        "timestamp": row.get("timestamp"),
        "currency": row.get("currency"),
        "raw": row,
    }


def get_daily_investor_trading(symbol: str, day: date) -> dict:
    """당일 수급만 반환한다. 미제공 개인 수급은 0이 아닌 None이다."""
    result = _request("GET", f"/api/v1/stocks/{_norm_stk_cd(symbol)}/investor-trading",
                      params={"count": 1, "until": day.isoformat()})
    rows = result.get("records", []) if isinstance(result, dict) else []
    row = next((r for r in rows if r.get("date") == day.isoformat()), None)
    if row is None:
        return {}
    out = {}
    for dest, key in (("foreign", "foreigner"), ("inst", "institution"), ("indiv", "individual")):
        value = (row.get(key) or {}).get("netBuyVolume")
        out[dest] = int(value) if value is not None else None
    return {**out, "date": day.isoformat(), "source": "toss",
            "unit": "주", "period_days": 1, "market_scope": "KRX+NXT",
            "updated_at": row.get("updatedAt"),
            "status": "provisional" if row.get("individual") is None else "daily",
            "update_time_basis": "whole_record"}


def get_orderbook(symbol: str, *, timeout: float = 10.0, max_attempts: int = 3) -> dict:
    return _request(
        "GET",
        "/api/v1/orderbook",
        params={"symbol": _norm_stk_cd(symbol) or symbol},
        timeout=timeout,
        max_attempts=max_attempts,
    ) or {}


def get_trades(symbol: str) -> list[dict]:
    result = _request("GET", "/api/v1/trades", params={"symbol": _norm_stk_cd(symbol) or symbol})
    if isinstance(result, list):
        return [x for x in result if isinstance(x, dict)]
    if isinstance(result, dict) and isinstance(result.get("trades"), list):
        return [x for x in result.get("trades") if isinstance(x, dict)]
    return []


def get_candles(
    symbol: str,
    *,
    interval: str = "1m",
    count: int = 100,
    before: str | datetime | None = None,
    adjusted: bool = True,
) -> dict:
    if isinstance(before, datetime):
        before_s = before.isoformat()
    else:
        before_s = str(before) if before else None
    return _request(
        "GET",
        "/api/v1/candles",
        params={
            "symbol": _norm_stk_cd(symbol) or symbol,
            "interval": interval,
            "count": max(1, min(200, int(count or 100))),
            "before": before_s,
            "adjusted": str(bool(adjusted)).lower(),
        },
    ) or {}


def _normalise_candle(item: dict) -> dict:
    ts = item.get("timestamp") or item.get("time") or item.get("date")
    return {
        "time": str(ts or ""),
        "open": _safe_float(item.get("openPrice") or item.get("open")),
        "high": _safe_float(item.get("highPrice") or item.get("high")),
        "low": _safe_float(item.get("lowPrice") or item.get("low")),
        "close": _safe_float(item.get("closePrice") or item.get("close")),
        "volume": _safe_float(item.get("volume")),
        "currency": item.get("currency"),
        "raw": item,
    }


def get_candle_rows(
    symbol: str,
    *,
    interval: str = "1m",
    count: int = 100,
    before: str | datetime | None = None,
    adjusted: bool = True,
) -> list[dict]:
    result = get_candles(symbol, interval=interval, count=count, before=before, adjusted=adjusted)
    rows = result.get("candles") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        rows = result if isinstance(result, list) else []
    out = [_normalise_candle(x) for x in rows if isinstance(x, dict)]
    out.sort(key=lambda x: str(x.get("time") or ""))
    return out


def get_ohlcv_df(symbol: str, days: int = 90):
    import pandas as pd

    rows = get_candle_rows(symbol, interval="1d", count=min(200, max(1, int(days or 90))))
    if not rows:
        return pd.DataFrame()
    records = []
    index = []
    for row in rows[-days:]:
        try:
            ts = pd.Timestamp(row["time"])
        except Exception:
            continue
        records.append(
            {
                "Open": row["open"],
                "High": row["high"],
                "Low": row["low"],
                "Close": row["close"],
                "Volume": row["volume"],
            }
        )
        index.append(ts)
    if not records:
        return pd.DataFrame()
    return pd.DataFrame(records, index=index)


def get_minute_chart(
    symbol: str,
    *,
    base_dt: str | None = None,
    count: int = 200,
    before: str | datetime | None = None,
) -> list[dict]:
    if before is None and base_dt:
        d = datetime.strptime(str(base_dt), "%Y%m%d").replace(tzinfo=_KST)
        before = d.replace(hour=23, minute=59, second=59)
    return get_candle_rows(symbol, interval="1m", count=count, before=before, adjusted=True)


def _parse_candle_dt(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_KST)
    return dt.astimezone(_KST)


def get_minute_chart_for_date(symbol: str, target_date: date, *, adjusted: bool = True) -> list[dict]:
    """Fetch all 1m candles for a KST date, following Toss 200-row pages."""
    start = datetime.combine(target_date, datetime.min.time(), tzinfo=_KST)
    end = start + timedelta(days=1)
    before: str | datetime | None = end
    out: list[dict] = []
    seen: set[str] = set()
    seen_cursors: set[str] = set()

    for _ in range(10):
        page = get_candles(symbol, interval="1m", count=200, before=before, adjusted=adjusted)
        raw_rows = page.get("candles") if isinstance(page, dict) else None
        if not isinstance(raw_rows, list) or any(not isinstance(row, dict) for row in raw_rows):
            raise TossApiError("Toss candle response is incomplete.", code="invalid-response")
        if not raw_rows:
            if page.get("nextBefore"):
                raise TossApiError("Toss candle page is empty before completion.", code="invalid-response")
            break

        oldest: datetime | None = None
        for raw in raw_rows:
            if not isinstance(raw, dict):
                continue
            row = _normalise_candle(raw)
            dt = _parse_candle_dt(row.get("time"))
            if dt is None:
                continue
            oldest = dt if oldest is None or dt < oldest else oldest
            if dt.date() != target_date:
                continue
            key = str(row.get("time") or "")
            if key in seen:
                continue
            seen.add(key)
            out.append(row)

        if oldest is not None and oldest < start:
            break
        next_before = page.get("nextBefore") if isinstance(page, dict) else None
        if not next_before:
            break
        if str(next_before) in seen_cursors:
            raise TossApiError("Toss candle pagination repeated a cursor.", code="invalid-response")
        seen_cursors.add(str(next_before))
        before = str(next_before)
    else:
        raise TossApiError("Toss minute candle pagination did not finish.", code="invalid-response")

    out.sort(key=lambda row: str(row.get("time") or ""))
    return out


def get_market_calendar_kr(day: date | str | None = None) -> dict:
    if isinstance(day, date):
        day_s = day.isoformat()
    elif day:
        day_s = str(day)[:10]
    else:
        day_s = None
    return _request("GET", "/api/v1/market-calendar/KR", params={"date": day_s}) or {}


def get_holdings(symbol: str | None = None) -> dict:
    params = {"symbol": _norm_stk_cd(symbol) or symbol} if symbol else None
    result = _request("GET", "/api/v1/holdings", params=params, account_required=True)
    return result if isinstance(result, dict) else {}


def get_orders(
    *,
    status: str = "OPEN",
    symbol: str | None = None,
    from_date: str | date | None = None,
    to_date: str | date | None = None,
    cursor: str | None = None,
    limit: int | None = None,
) -> dict:
    def _date_s(v: str | date | None) -> str | None:
        return v.isoformat() if isinstance(v, date) else (str(v) if v else None)

    result = _request(
        "GET",
        "/api/v1/orders",
        params={
            "status": str(status or "OPEN").upper(),
            "symbol": _norm_stk_cd(symbol) or symbol,
            "from": _date_s(from_date),
            "to": _date_s(to_date),
            "cursor": cursor,
            "limit": limit,
        },
        account_required=True,
    )
    _validate_order_page(result)
    return result


def _validate_order_page(result: Any) -> None:
    if (not isinstance(result, dict) or not isinstance(result.get("orders"), list)
            or any(not isinstance(row, dict) for row in result["orders"])
            or not isinstance(result.get("hasNext"), bool)
            or "nextCursor" not in result
            or (result["nextCursor"] is not None and not isinstance(result["nextCursor"], str))):
        raise TossApiError("Toss order history response is incomplete.", code="invalid-response")
    for row in result["orders"]:
        execution = row.get("execution")
        if (not row.get("orderId") or not row.get("symbol") or row.get("side") not in {"BUY", "SELL"}
                or not isinstance(execution, dict)):
            raise TossApiError("Toss order history contains an invalid order.", code="invalid-response")
        qty = _safe_float(execution.get("filledQuantity"), None)
        price = _safe_float(execution.get("averageFilledPrice"), None)
        if (qty is None or not math.isfinite(qty) or qty < 0
                or (qty > 0 and (price is None or not math.isfinite(price) or price <= 0
                                  or _parse_candle_dt(execution.get("filledAt")) is None))):
            raise TossApiError("Toss order history contains an invalid execution.", code="invalid-response")


def get_open_orders(symbol: str | None = None) -> list[dict]:
    result = get_orders(status="OPEN", symbol=symbol)
    rows = result.get("orders") if isinstance(result, dict) else []
    return [x for x in rows if isinstance(x, dict)]


def iter_orders(
    *,
    status: str = "OPEN",
    symbol: str | None = None,
    from_date: str | date | None = None,
    to_date: str | date | None = None,
    limit: int = 100,
) -> list[dict]:
    """Return all order rows, following CLOSED pagination when supported."""
    rows: list[dict] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    status_s = str(status or "OPEN").upper()
    while True:
        result = get_orders(
            status=status_s,
            symbol=symbol,
            from_date=from_date,
            to_date=to_date,
            cursor=cursor,
            limit=max(1, min(100, int(limit or 100))),
        )
        _validate_order_page(result)
        rows.extend(result["orders"])
        if status_s == "OPEN":
            break
        if not result["hasNext"]:
            break
        next_cursor = result["nextCursor"]
        if not next_cursor or next_cursor in seen_cursors:
            raise TossApiError("Toss order pagination did not advance.", code="invalid-response")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return rows


def get_closed_orders(
    *,
    symbol: str | None = None,
    from_date: str | date | None = None,
    to_date: str | date | None = None,
    limit: int = 100,
) -> list[dict]:
    return iter_orders(
        status="CLOSED",
        symbol=symbol,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
    )


def get_order(order_id: str) -> dict:
    if not order_id:
        return {}
    result = _request("GET", f"/api/v1/orders/{order_id}", account_required=True)
    return result if isinstance(result, dict) else {}


def get_buying_power(currency: str = "KRW") -> dict:
    result = _request(
        "GET",
        "/api/v1/buying-power",
        params={"currency": str(currency or "KRW").upper()},
        account_required=True,
    )
    return result if isinstance(result, dict) else {}


def get_sellable_quantity(symbol: str) -> dict:
    result = _request(
        "GET",
        "/api/v1/sellable-quantity",
        params={"symbol": _norm_stk_cd(symbol) or symbol},
        account_required=True,
    )
    return result if isinstance(result, dict) else {}


def get_commissions() -> list[dict]:
    result = _request("GET", "/api/v1/commissions", account_required=True)
    if isinstance(result, list):
        return [x for x in result if isinstance(x, dict)]
    return []
