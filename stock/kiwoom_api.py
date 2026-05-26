# stock/kiwoom_api.py
# 키움증권 REST API 클라이언트
#
# 토큰 자동 관리 (24시간 유효, 만료 1시간 전 자동 갱신)
# 모든 국내주식 데이터를 키움 API로 통합
#
# 대체 대상:
#   pykrx / FinanceDataReader → ka10081 (일봉), ka10099 (종목마스터)
#   네이버 integration API    → ka10007 (시세표성정보)
#   네이버 polling API        → ka10003 (체결정보)
#   네이버 askingPrice API    → ka10004 (호가)
#   pykrx 투자자별            → ka10066 (장마감후 투자자별 매매)
#
# 신규:
#   kt10000/kt10001 (매수/매도 주문)
#   ka00001 (계좌번호 조회)
#
# 엔드포인트 매핑 (키움 코딩 어시스턴트 확인):
#   /oauth2/token      — au10001 토큰 발급
#   /api/dostk/stkinfo — ka10099 종목마스터, ka10003 체결정보
#   /api/dostk/chart   — ka10081 일봉차트
#   /api/dostk/mrkcond — ka10004 호가, ka10007 시세표성정보, ka10066 투자자별
#   /api/dostk/ordr    — kt10000 매수, kt10001 매도
#   /api/dostk/acnt    — ka00001 계좌번호

import logging
import json
import threading
import requests
import time as _time
from datetime import datetime, timedelta
from config import KIWOOM_APP_KEY, KIWOOM_SECRET_KEY

# API 호출 간 최소 간격 (429 방지). set_rest_call_min_interval 로 조정 가능.
_DEFAULT_MIN_CALL_INTERVAL = 0.3  # 초
_MIN_CALL_INTERVAL = _DEFAULT_MIN_CALL_INTERVAL
_last_call_ts: float = 0.0
_REST_CALL_LOCK = threading.RLock()
_TOKEN_LOCK = threading.RLock()
_CIRCUIT_LOCK = threading.RLock()
_intraday_investor_cache: tuple[float, dict] | None = None

# Circuit Breaker — 연쇄 실패 방지
_CIRCUIT_FAILURE_THRESHOLD = 3
_CIRCUIT_RECOVERY_TIMEOUT = 300  # 5분
_circuit_failure_count = 0
_circuit_last_failure = 0.0
_circuit_open = False

logger = logging.getLogger("sori.stock.kiwoom_api")

_HOST = "https://api.kiwoom.com"


class KiwoomCircuitOpen(RuntimeError):
    """Circuit Breaker가 열린 동안 호출을 빠르게 차단할 때 사용."""


class KiwoomUnavailable(RuntimeError):
    """키움 API 자격 정보가 없어 키움 전용 기능을 사용할 수 없을 때 사용."""


def is_configured() -> bool:
    """키움 REST API 호출에 필요한 키가 모두 설정되어 있는지 확인한다."""
    return bool(KIWOOM_APP_KEY and KIWOOM_SECRET_KEY)


def require_configured(api_id: str = "") -> None:
    """키움 미설정 환경에서는 네트워크 호출 전에 빠르게 중단한다."""
    if is_configured():
        return
    suffix = f" ({api_id})" if api_id else ""
    raise KiwoomUnavailable(
        f"키움 API 키 미설정{suffix}: KIWOOM_APP_KEY / KIWOOM_SECRET_KEY 필요"
    )

# ─────────────────────────────────────────
# 토큰 관리
# ─────────────────────────────────────────

_token: str | None = None
_token_expires: datetime | None = None


def _invalidate_token():
    """메모리 토큰 강제 무효화 (인증 오류 시 재발급 유도)."""
    global _token, _token_expires
    with _TOKEN_LOCK:
        _token = None
        _token_expires = None


def _issue_token() -> str:
    """접근토큰 발급 (au10001). 24시간 유효."""
    global _token, _token_expires

    with _TOKEN_LOCK:
        require_configured("au10001")

        res = _requests_post_resilient(
            f"{_HOST}/oauth2/token",
            logger_api_id="au10001",
            headers={"Content-Type": "application/json;charset=UTF-8"},
            json={
                "grant_type": "client_credentials",
                "appkey": KIWOOM_APP_KEY,
                "secretkey": KIWOOM_SECRET_KEY,
            },
            timeout=10,
        )
        res.raise_for_status()
        body = res.json()

        if str(body.get("return_code", "-1")) != "0":
            raise RuntimeError(f"토큰 발급 실패: {body.get('return_msg', body)}")

        _token = body["token"]
        # expires_dt: "YYYYMMDDHHMMSS"
        exp_str = body.get("expires_dt", "")
        if exp_str:
            _token_expires = datetime.strptime(exp_str, "%Y%m%d%H%M%S")
        else:
            _token_expires = datetime.now() + timedelta(hours=23)

        logger.info("키움 토큰 발급 완료 (만료: %s)", _token_expires.strftime("%m/%d %H:%M"))
        return _token


def get_token() -> str:
    """유효한 토큰 반환. 만료 1시간 전이면 자동 갱신."""
    global _token, _token_expires
    with _TOKEN_LOCK:
        if _token and _token_expires and datetime.now() < _token_expires - timedelta(hours=1):
            return _token
        return _issue_token()


# ─────────────────────────────────────────
# 공통 API 호출
# ─────────────────────────────────────────

def _parse_int(val) -> int:
    """키움 응답값 → 정수 변환. 부호/콤마/공백 처리. 마이너스 보존 (등락 등)."""
    s = str(val or "0").replace(",", "").replace("+", "").strip()
    try:
        return int(s)
    except ValueError:
        return 0


def _parse_price(val) -> int:
    """
    가격 파싱 — 키움은 하락 시 음수 부호로 방향을 표시 (실제 음수 아님).
    예: '-214500' → 214500 (삼성전자 현재가 214,500원)
    """
    return abs(_parse_int(val))


def _parse_float(val) -> float:
    """키움 응답값 → 실수 변환."""
    s = str(val or "0").replace(",", "").replace("+", "").strip()
    try:
        return float(s)
    except ValueError:
        return 0.0


def _check_circuit(api_id: str) -> None:
    """Circuit Breaker 상태를 스레드 안전하게 확인한다."""
    global _circuit_failure_count, _circuit_open
    with _CIRCUIT_LOCK:
        if not _circuit_open:
            return
        if _time.time() - _circuit_last_failure > _CIRCUIT_RECOVERY_TIMEOUT:
            _circuit_open = False
            _circuit_failure_count = 0
            logger.info("키움 API Circuit Breaker 복구 — 재시도")
            return

        remaining = int(_CIRCUIT_RECOVERY_TIMEOUT - (_time.time() - _circuit_last_failure))
        raise KiwoomCircuitOpen(
            f"키움 API Circuit Breaker OPEN ({api_id}) — {remaining}초 후 복구"
        )


def _mark_call_success() -> None:
    """성공 호출 후 Circuit Breaker 카운터를 초기화한다."""
    global _circuit_failure_count
    with _CIRCUIT_LOCK:
        _circuit_failure_count = 0


def _mark_call_failure(api_id: str, error: Exception) -> None:
    """실패 호출을 기록하고 임계치 도달 시 Circuit Breaker를 연다."""
    global _circuit_failure_count, _circuit_last_failure, _circuit_open

    should_alert = False
    with _CIRCUIT_LOCK:
        _circuit_failure_count += 1
        if _circuit_failure_count >= _CIRCUIT_FAILURE_THRESHOLD and not _circuit_open:
            _circuit_open = True
            _circuit_last_failure = _time.time()
            should_alert = True
            logger.error(
                "키움 API Circuit Breaker OPEN (%s) — %d회 연속 실패",
                api_id, _circuit_failure_count,
            )

    if not should_alert:
        return

    try:
        from telegram_bot.sender import send_error_alert
        send_error_alert(
            "키움 API 장애",
            Exception(
                f"Circuit Breaker OPEN ({api_id})\n"
                f"→ 네이버 API fallback으로 자동 전환됩니다.\n"
                f"연속 실패: {_circuit_failure_count}회 | 원인: {error}"
            ),
        )
    except Exception:
        pass


def _is_transient_network_error(exc: BaseException) -> bool:
    """
    DNS 실패·연결 끊김·타임아웃 등 키움 서버 논리 오류가 아닌 일시 네트워크 계열.
    이런 경우 Circuit Breaker·텔레그램 장애 알림을 건너뛴다(재시도 후에도 실패하면 로그만).
    """
    chain: list[BaseException] = []
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__

    for e in chain:
        if isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
            return True
        if isinstance(e, OSError):
            en = getattr(e, "errno", None)
            # Windows: 11001 getaddrinfo, 11002 host not found; POSIX name resolution often -2/-5
            if en in (11001, 11002, -2, -3):
                return True
            low = str(e).lower()
            if any(x in low for x in ("getaddrinfo", "name resolution", "failed to resolve", "temporary failure")):
                return True
    return False


def _requests_post_resilient(url: str, *, logger_api_id: str, **kwargs):
    """
    짧은 재시도로 일시 DNS/연결 오류 완화. 실패 시 마지막 예외를 그대로 raise.
    """
    delays = (0.6, 1.4, 2.5)
    last_exc: BaseException | None = None
    for attempt, delay in enumerate(delays):
        try:
            return requests.post(url, **kwargs)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            last_exc = e
            if attempt < len(delays) - 1:
                logger.warning(
                    "키움 연결 일시 실패 (%s) — %.1fs 후 재시도 [%d/%d]: %s",
                    logger_api_id, delay, attempt + 1, len(delays), e,
                )
                _time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def get_rest_call_min_interval() -> float:
    """REST 호출 사이 최소 대기(초)."""
    with _REST_CALL_LOCK:
        return float(_MIN_CALL_INTERVAL)


def set_rest_call_min_interval(seconds: float | None) -> None:
    """
    REST 호출 간격을 임시로 바꾼다. None 이면 기본값(0.3초)으로 복구.
    워크포워드 등 대량 조회 후 반드시 복구할 것.
    """
    global _MIN_CALL_INTERVAL
    with _REST_CALL_LOCK:
        if seconds is None:
            _MIN_CALL_INTERVAL = _DEFAULT_MIN_CALL_INTERVAL
        else:
            _MIN_CALL_INTERVAL = max(0.08, min(5.0, float(seconds)))


def _wait_for_call_slot_locked() -> None:
    """REST 호출 락 안에서 전역 호출 간격을 보장한다."""
    global _last_call_ts
    now = _time.monotonic()
    elapsed = now - _last_call_ts
    gap = _MIN_CALL_INTERVAL
    if elapsed < gap:
        _time.sleep(gap - elapsed)
    _last_call_ts = _time.monotonic()


def _call(api_id: str, endpoint: str, data: dict,
          cont_yn: str = "N", next_key: str = "") -> dict:
    """
    키움 REST API 공통 호출.
    - 호출 간격 보장 (429 방지)
    - Circuit Breaker: 3회 연속 실패 시 5분간 차단 → fallback 유도
    """
    require_configured(api_id)
    _check_circuit(api_id)

    try:
        with _REST_CALL_LOCK:
            _check_circuit(api_id)
            token = get_token()
            headers = {
                "Content-Type": "application/json;charset=UTF-8",
                "authorization": f"Bearer {token}",
                "cont-yn": cont_yn,
                "next-key": next_key,
                "api-id": api_id,
            }
            last_response = None

            for _attempt in range(5):
                _wait_for_call_slot_locked()
                res = _requests_post_resilient(
                    f"{_HOST}{endpoint}",
                    logger_api_id=api_id,
                    headers=headers,
                    json=data,
                    timeout=10,
                )
                last_response = res
                if res.status_code == 429:
                    wait = int(res.headers.get("Retry-After", "3"))
                    wait = max(5, min(wait, 45))
                    logger.warning("429 Rate Limit (%s) — %s초 후 재시도 [%d/5]", api_id, wait, _attempt + 1)
                    if _attempt >= 4:
                        raise RuntimeError(f"키움 API 429 Rate Limit 재시도 초과 ({api_id})")
                    _time.sleep(wait)
                    continue

                res.raise_for_status()
                body = res.json()

                rc = str(body.get("return_code"))
                msg = str(body.get("return_msg", ""))

                # 키움 인증 토큰 만료/무효(8005) 시 1회 이상 즉시 재발급 후 재시도
                if ("8005" in msg or "Token이 유효하지 않습니다" in msg) and _attempt < 2:
                    logger.warning("키움 토큰 무효 감지 (%s) — 토큰 재발급 후 재시도 [%d/5]", api_id, _attempt + 1)
                    _invalidate_token()
                    token = get_token()
                    headers["authorization"] = f"Bearer {token}"
                    _time.sleep(0.2)
                    continue

                # return_code는 http 200이어도 실패일 수 있으므로 성공/실패 모두 body 유지
                break
            else:
                raise RuntimeError(f"키움 API 응답 처리 실패 ({api_id})")

            rc = body.get("return_code")
            if str(rc) not in ("0", "None"):
                logger.warning("키움 API %s 오류: [%s] %s", api_id, rc, body.get("return_msg", ""))

            # 연속조회 키를 헤더에서 body로 병합 (편의)
            if last_response is not None:
                for hk in ("cont-yn", "next-key"):
                    if hk in last_response.headers:
                        body[hk] = last_response.headers[hk]

            # 성공 → Circuit Breaker 리셋
            _mark_call_success()
            return body
    except Exception as e:
        if not isinstance(e, KiwoomCircuitOpen):
            if _is_transient_network_error(e):
                logger.warning(
                    "키움 API 네트워크 일시 오류 (%s) — Circuit/알림 생략: %s",
                    api_id,
                    e,
                )
            else:
                _mark_call_failure(api_id, e)
        raise


def _call_all(api_id: str, endpoint: str, data: dict, list_key: str = "list") -> list:
    """연속 조회까지 처리하여 전체 리스트 반환."""
    all_items = []
    next_key = ""
    cont_yn = "N"

    while True:
        body = _call(api_id, endpoint, data, cont_yn=cont_yn, next_key=next_key)
        items = body.get(list_key, [])
        all_items.extend(items)

        # 연속 조회 체크
        if body.get("cont-yn") == "Y":
            next_key = body.get("next-key", "")
            cont_yn = "Y"
            if not next_key:
                break
        else:
            break

    return all_items


# ─────────────────────────────────────────
# 계좌번호 조회 (ka00001)
# ─────────────────────────────────────────

def get_account() -> str:
    """
    계좌번호 조회.
    엔드포인트: /api/dostk/acnt
    요청: 없음 (빈 dict)
    응답: acctNo
    """
    body = _call("ka00001", "/api/dostk/acnt", {})
    return body.get("acctNo", "")


# ─────────────────────────────────────────
# 종목 마스터 (ka10099)
# ─────────────────────────────────────────

_master_cache: dict | None = None
_master_ts: float = 0


def get_stock_master(refresh: bool = False) -> dict:
    """
    전 종목 마스터. 1일 1회 캐시.
    엔드포인트: /api/dostk/stkinfo
    요청: mrkt_tp (0=코스피, 10=코스닥)
    응답: list[{code, name, listCount, marketName, nxtEnable, ...}]
    반환: {code: {"name": str, "market": str, "shares": int, "nxt_enable": bool}, ...}
    """
    global _master_cache, _master_ts

    if not refresh and _master_cache and (_time.time() - _master_ts < 86400):
        return _master_cache

    master = {}
    for mrkt_tp in ("0", "10"):  # 코스피, 코스닥
        items = _call_all("ka10099", "/api/dostk/stkinfo", {"mrkt_tp": mrkt_tp})
        for item in items:
            code = item.get("code", "").strip()
            if code:
                master[code] = {
                    "name": item.get("name", "").strip(),
                    "market": item.get("marketName", "").strip(),
                    "shares": _parse_int(item.get("listCount", "0")),
                    "nxt_enable": str(item.get("nxtEnable", "")).strip().upper() == "Y",
                }

    _master_cache = master
    _master_ts = _time.time()
    logger.info("키움 종목 마스터 로드: %d종목", len(master))
    return master


def name_to_code(name: str) -> str | None:
    """종목명 → 종목코드."""
    name = name.strip()
    if name.isdigit() and len(name) == 6:
        return name
    master = get_stock_master()
    # 완전 일치
    for code, info in master.items():
        if info["name"] == name:
            return code
    # 부분 일치
    for code, info in master.items():
        if name in info["name"]:
            return code
    return None


def code_to_name(code: str) -> str:
    """종목코드 → 종목명."""
    master = get_stock_master()
    return master.get(code, {}).get("name", code)


def get_market_type(code: str) -> str:
    """종목코드 → 'KOSPI' / 'KOSDAQ' / 'UNKNOWN'."""
    master = get_stock_master()
    market = master.get(code, {}).get("market", "")
    if "코스피" in market:
        return "KOSPI"
    elif "코스닥" in market:
        return "KOSDAQ"
    return "UNKNOWN"


# ─────────────────────────────────────────
# 일봉 차트 (ka10081)
# ─────────────────────────────────────────

def get_ohlcv(code: str, days: int = 90) -> list[dict]:
    """
    일봉 OHLCV 반환.
    엔드포인트: /api/dostk/chart
    요청: stk_cd, base_dt (YYYYMMDD), upd_stkpc_tp (0/1)
    응답: stk_dt_pole_chart_qry[{dt, open_pric, high_pric, low_pric, cur_prc, trde_qty, trde_prica}]
    """
    base_dt = datetime.today().strftime("%Y%m%d")
    items = _call_all(
        "ka10081", "/api/dostk/chart",
        {"stk_cd": code, "base_dt": base_dt, "upd_stkpc_tp": "1"},
        list_key="stk_dt_pole_chart_qry",
    )

    rows = []
    for item in items:
        rows.append({
            "date": item.get("dt", "").strip(),
            "open": _parse_price(item.get("open_pric")),
            "high": _parse_price(item.get("high_pric")),
            "low": _parse_price(item.get("low_pric")),
            "close": _parse_price(item.get("cur_prc")),
            "volume": _parse_int(item.get("trde_qty")),
            "value": _parse_int(item.get("trde_prica")),  # 거래대금
        })

    rows.sort(key=lambda r: r["date"])
    return rows[-days:]


def get_ohlcv_df(code: str, days: int = 90):
    """일봉 OHLCV를 pandas DataFrame으로 반환 (기존 data.py 호환)."""
    import pandas as pd

    rows = get_ohlcv(code, days)
    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    df.index = pd.to_datetime(df["date"], format="%Y%m%d")
    df = df[["open", "high", "low", "close", "volume"]]
    df.columns = ["Open", "High", "Low", "Close", "Volume"]
    return df


# ─────────────────────────────────────────
# 시세표성정보 (ka10007) — PER/PBR/시가총액/현재가
# ─────────────────────────────────────────

def get_stock_info(code: str) -> dict:
    """
    종목 시세 + 펀더멘탈 통합 조회.
    엔드포인트: /api/dostk/mrkcond
    요청: stk_cd
    응답: cur_prc, flu_rt, open_pric, high_pric, low_pric, trde_qty, trde_prica,
          per, pbr, eps, flo_stkcnt, pred_close_pric, ...
    """
    body = _call("ka10007", "/api/dostk/mrkcond", {"stk_cd": code})

    price = _parse_price(body.get("cur_prc"))
    prev_close = _parse_int(body.get("pred_close_pric"))   # 전일종가는 부호 없음
    change_pct = _parse_float(body.get("flu_rt"))
    change = round(price * change_pct / 100) if price and change_pct else 0

    return {
        # 시세
        "price": price,
        "change": change,
        "change_pct": change_pct,
        "open": _parse_price(body.get("open_pric")),
        "high": _parse_price(body.get("high_pric")),
        "low": _parse_price(body.get("low_pric")),
        "volume": _parse_int(body.get("trde_qty")),
        # 거래대금: ka10007은 백만원 단위 → 원 변환. 장 전/후엔 0이므로 전일 값 폴백
        "value": (_parse_int(body.get("trde_prica")) or _parse_int(body.get("pred_trde_prica"))) * 1_000_000,
        "prev_close": prev_close,
        "prev_volume": _parse_int(body.get("pred_trde_qty")),
        "shares": _parse_int(body.get("flo_stkcnt")),       # 상장주식수
        # 펀더멘탈 — ka10007 미제공, 0으로 반환 (필요 시 Naver fallback)
        "per": 0.0,
        "pbr": 0.0,
        "eps": 0.0,
        # 한도가
        "upper_limit": _parse_price(body.get("upl_pric")),
        "lower_limit": _parse_price(body.get("lst_pric")),
        # 신호
        "signal": "상승" if change_pct > 0 else "하락" if change_pct < 0 else "보합",
        "name": body.get("stk_nm", "").strip(),
    }


def get_fundamental(code: str) -> dict:
    """PER, PBR, EPS, 시가총액 반환 (기존 data.py 호환)."""
    info = get_stock_info(code)
    shares = info.get("shares", 0)
    price = info.get("price", 0)
    market_cap = shares * price

    return {
        "per": round(info.get("per", 0), 2),
        "pbr": round(info.get("pbr", 0), 2),
        "eps": round(info.get("eps", 0), 0),
        "div": 0,  # ka10007에 배당수익률 없음 — 필요 시 별도 API
        "market_cap": market_cap,
        "market_cap_str": f"{market_cap // 100_000_000:,}억원" if market_cap else "N/A",
    }


# ─────────────────────────────────────────
# 현재가 / 체결정보 (ka10003)
# ─────────────────────────────────────────

def get_current_price(code: str) -> dict:
    """
    체결정보 조회 (실시간 현재가).
    엔드포인트: /api/dostk/stkinfo
    요청: stk_cd
    응답: cntr_infr[{cur_prc, pred_pre, pre_rt, acc_trde_qty, cntr_str, ...}]
    """
    body = _call("ka10003", "/api/dostk/stkinfo", {"stk_cd": code})
    items = body.get("cntr_infr", [])

    if not items:
        return {}

    latest = items[0]  # 최신 체결
    price = _parse_price(latest.get("cur_prc"))
    change = _parse_int(latest.get("pred_pre"))          # 등락금액 — 부호 보존
    change_pct = _parse_float(latest.get("pre_rt"))      # 등락률 — 부호 보존
    volume = _parse_int(latest.get("acc_trde_qty"))
    strength = _parse_float(latest.get("cntr_str"))      # 체결강도

    return {
        "price": price,
        "change": change,
        "change_pct": change_pct,
        "volume": volume,
        "strength": strength,
        "signal": "상승" if change_pct > 0 else "하락" if change_pct < 0 else "보합",
    }


# ─────────────────────────────────────────
# 호가 (ka10004)
# ─────────────────────────────────────────

def get_orderbook(code: str) -> dict:
    """
    호가 잔량 조회.
    엔드포인트: /api/dostk/mrkcond
    요청: stk_cd
    응답: tot_sel_req (총매도잔량), tot_buy_req (총매수잔량),
          sel_1th_pre_bid~10th, buy_1th_pre_bid~10th (호가/잔량)
    """
    # 키움 ka10004 호가 필드명 패턴:
    #   1호가: sel_fpr_bid / sel_fpr_req, buy_fpr_bid / buy_fpr_req
    #   2~10호가: sel_Nth_pre_bid / sel_Nth_pre_req (N=2..10)
    body = _call("ka10004", "/api/dostk/mrkcond", {"stk_cd": code})

    sell_total = _parse_int(body.get("tot_sel_req"))
    buy_total = _parse_int(body.get("tot_buy_req"))
    total = buy_total + sell_total

    asks = [
        {"price": _parse_price(body.get("sel_fpr_bid")),
         "qty":   _parse_int(body.get("sel_fpr_req"))},
    ]
    bids = [
        {"price": _parse_price(body.get("buy_fpr_bid")),
         "qty":   _parse_int(body.get("buy_fpr_req"))},
    ]
    for i in range(2, 11):
        asks.append({
            "price": _parse_price(body.get(f"sel_{i}th_pre_bid")),
            "qty":   _parse_int(body.get(f"sel_{i}th_pre_req")),
        })
        bids.append({
            "price": _parse_price(body.get(f"buy_{i}th_pre_bid")),
            "qty":   _parse_int(body.get(f"buy_{i}th_pre_req")),
        })

    return {
        "buy_total": buy_total,
        "sell_total": sell_total,
        "buy_ratio": round(buy_total / total * 100, 1) if total > 0 else 50.0,
        "asks": asks,   # 매도호가 1~10단계 (낮은 것부터)
        "bids": bids,   # 매수호가 1~10단계 (높은 것부터)
    }


# ─────────────────────────────────────────
# 투자자별 매매동향 (ka10063 장중, ka10066 장마감후)
# ─────────────────────────────────────────
# 주의: 시장 전체 조회 API (종목별 X)
# 응답에서 종목코드로 필터링

def get_intraday_investor_trading_map(
    market: str = "000",
    stex_tp: str = "3",
    *,
    cache_ttl_sec: float = 45.0,
) -> dict:
    """
    ka10063 장중투자자별매매요청으로 외국인/기관계 순매수 수량을 한 번에 조회한다.

    15:00 오버나이트 추천처럼 장마감 전후 최신 수급이 필요한 흐름에서 사용한다.
    반환: code6 -> {foreign, inst, indiv, source, ...}
    """
    global _intraday_investor_cache
    now = _time.time()
    if _intraday_investor_cache and now - _intraday_investor_cache[0] < cache_ttl_sec:
        return {k: dict(v) for k, v in _intraday_investor_cache[1].items()}

    def fetch(invsr: str) -> list[dict]:
        return _call_all(
            "ka10063",
            "/api/dostk/mrkcond",
            {
                "mrkt_tp": market,
                "amt_qty_tp": "2",       # 수량 기준
                "invsr": invsr,          # 6=외국인, 7=기관계
                "frgn_all": "0",
                "smtm_netprps_tp": "0",
                "stex_tp": stex_tp,
            },
            list_key="opmr_invsr_trde",
        )

    out: dict[str, dict] = {}
    for investor_key, invsr in (("foreign", "6"), ("inst", "7")):
        for item in fetch(invsr):
            code = str(item.get("stk_cd", "")).strip().split("_")[0]
            if not code:
                continue
            reported_net = _parse_int(item.get("netprps_qty"))
            buy_qty = _parse_int(item.get("buy_qty"))
            sell_qty = _parse_int(item.get("sell_qty"))
            net_qty = reported_net
            if net_qty == 0 and (buy_qty or sell_qty):
                net_qty = buy_qty - sell_qty
            row = out.setdefault(
                code,
                {
                    "foreign": 0,
                    "inst": 0,
                    "indiv": 0,
                    "source": "ka10063",
                    "name": str(item.get("stk_nm", "")).strip(),
                },
            )
            row[investor_key] = net_qty
            row[f"{investor_key}_reported_net"] = reported_net
            row[f"{investor_key}_buy"] = buy_qty
            row[f"{investor_key}_sell"] = sell_qty
            row[f"{investor_key}_prev_net"] = _parse_int(item.get("prev_pot_netprps_qty"))
            row[f"{investor_key}_net_change"] = _parse_int(item.get("netprps_irds"))
            if not row.get("name"):
                row["name"] = str(item.get("stk_nm", "")).strip()

    _intraday_investor_cache = (now, {k: dict(v) for k, v in out.items()})
    return out


def get_intraday_investor_trading(code: str, market: str = "000", stex_tp: str = "3") -> dict:
    """ka10063 장중투자자별매매요청에서 특정 종목의 외국인/기관 순매수를 추출한다."""
    code6 = str(code or "").strip().split("_")[0]
    if not code6:
        return {"foreign": 0, "inst": 0, "indiv": 0, "source": "ka10063"}
    return dict(
        get_intraday_investor_trading_map(market=market, stex_tp=stex_tp).get(
            code6,
            {"foreign": 0, "inst": 0, "indiv": 0, "source": "ka10063"},
        )
    )


def get_investor_trading(code: str, market: str = "000",
                         stex_tp: str = "3") -> dict:
    """
    장마감후 투자자별 매매동향에서 특정 종목 추출.
    엔드포인트: /api/dostk/mrkcond
    요청: mrkt_tp (000=전체, 001=코스피, 101=코스닥),
          amt_qty_tp (1=금액, 2=수량), trde_tp (0=순매수),
          stex_tp (1=KRX, 2=NXT, 3=통합)
    응답: opaf_invsr_trde[{stk_cd, stk_nm, ind_invsr, frgnr_invsr, orgn, ...}]
    """
    req = {
        "mrkt_tp": market,
        "amt_qty_tp": "2",   # 수량 기준
        "trde_tp": "0",      # 순매수
        "stex_tp": stex_tp,
    }

    # 연속조회로 전 종목 탐색 (stex_tp=3 통합 시 코드에 '_AL' suffix)
    cont_yn, next_key = "N", ""
    while True:
        body = _call("ka10066", "/api/dostk/mrkcond", req,
                     cont_yn=cont_yn, next_key=next_key)
        for item in body.get("opaf_invsr_trde", []):
            item_code = item.get("stk_cd", "").strip().split("_")[0]
            if item_code == code:
                return {
                    "foreign": _parse_int(item.get("frgnr_invsr")),
                    "inst": _parse_int(item.get("orgn")),
                    "indiv": _parse_int(item.get("ind_invsr")),
                    "name": item.get("stk_nm", "").strip(),
                    "source": "ka10066",
                }
        if body.get("cont-yn") == "Y":
            next_key = body.get("next-key", "")
            cont_yn = "Y"
            if not next_key:
                break
        else:
            break

    return {"foreign": 0, "inst": 0, "indiv": 0, "source": "ka10066"}


def get_investor_trading_top(market: str = "000", limit: int = 20) -> list[dict]:
    """투자자별 매매 상위 종목 전체 반환 (스크리너용)."""
    items = _call_all(
        "ka10066", "/api/dostk/mrkcond",
        {"mrkt_tp": market, "amt_qty_tp": "2", "trde_tp": "0", "stex_tp": "3"},
        list_key="opaf_invsr_trde",
    )

    results = []
    for item in items[:limit]:
        results.append({
            "code": item.get("stk_cd", "").strip(),
            "name": item.get("stk_nm", "").strip(),
            "price": _parse_int(item.get("cur_prc")),
            "change_pct": _parse_float(item.get("flu_rt")),
            "foreign": _parse_int(item.get("frgnr_invsr")),
            "inst": _parse_int(item.get("orgn")),
            "indiv": _parse_int(item.get("ind_invsr")),
        })
    return results


# ─────────────────────────────────────────
# 뉴스
# ─────────────────────────────────────────
# 키움 REST API는 뉴스 조회 API를 제공하지 않음 (코딩 어시스턴트 확인 완료).
# HTS 뉴스는 REST API로 접근 불가 — 텔레그램 채널(channel_reader) + 네이버 뉴스(theme_news)로 대체.


# ─────────────────────────────────────────
# 주문 (매매 파트 — 2번 파트 핵심)
# ─────────────────────────────────────────
# trde_tp: 0=보통(지정가), 3=시장가, 5=조건부지정가
# dmst_stex_tp: KRX, NXT, SOR(스마트오더라우팅)

def buy_stock(code: str, qty: int, price: int = 0,
              trde_tp: str = "3", stex: str = "KRX") -> dict:
    """
    매수 주문 (kt10000).
    엔드포인트: /api/dostk/ordr
    trde_tp: "0"=지정가, "3"=시장가, "5"=조건부지정가
    반환: {"ord_no": 주문번호, "dmst_stex_tp": 거래소}
    """
    data = {
        "dmst_stex_tp": stex,
        "stk_cd": code,
        "ord_qty": str(qty),
        "ord_uv": str(price) if price else "",
        "trde_tp": trde_tp,
        "cond_uv": "",
    }
    body = _call("kt10000", "/api/dostk/ordr", data)
    ord_no = body.get("ord_no", "")
    logger.info("매수 주문: %s %d주 → 주문번호 %s", code, qty, ord_no)
    return body


def sell_stock(code: str, qty: int, price: int = 0,
               trde_tp: str = "3", stex: str = "KRX") -> dict:
    """
    매도 주문 (kt10001).
    엔드포인트: /api/dostk/ordr
    반환: {"ord_no": 주문번호, "dmst_stex_tp": 거래소}
    """
    data = {
        "dmst_stex_tp": stex,
        "stk_cd": code,
        "ord_qty": str(qty),
        "ord_uv": str(price) if price else "",
        "trde_tp": trde_tp,
        "cond_uv": "",
    }
    body = _call("kt10001", "/api/dostk/ordr", data)
    ord_no = body.get("ord_no", "")
    logger.info("매도 주문: %s %d주 → 주문번호 %s", code, qty, ord_no)
    return body


# ═════════════════════════════════════════
# 조건검색 (ka10171~ka10174) — WebSocket
# ═════════════════════════════════════════

def _ws_call(api_id: str, request_body: dict, timeout: int = 10) -> dict:
    """WebSocket으로 단발 요청을 본내고 첫 응답을 기다림."""
    import json
    import queue as _queue
    import websocket as _ws

    result_queue = _queue.Queue()

    def on_message(ws, message):
        try:
            result_queue.put(json.loads(message))
        except json.JSONDecodeError:
            logger.warning("WebSocket 메시지 JSON 파싱 실패: %s", message[:100])
        ws.close()

    def on_error(ws, error):
        logger.warning("WebSocket 오류 (%s): %s", api_id, error)
        ws.close()

    def on_open(ws):
        ws.send(json.dumps(request_body))

    ws_url = f"{_HOST.replace('https', 'wss')}:10000/api/dostk/websocket"
    headers = [
        f"authorization: Bearer {get_token()}",
        f"api-id: {api_id}",
    ]

    ws = _ws.WebSocketApp(
        ws_url,
        header=headers,
        on_open=on_open,
        on_message=on_message,
        on_error=on_error,
    )
    ws.run_forever()

    try:
        return result_queue.get(timeout=timeout)
    except _queue.Empty:
        logger.warning("WebSocket 응답 타임아웃 (%s)", api_id)
        return {}


def _parse_condition_code(raw: str) -> str:
    """키움 조건검색 종목코드 'A005930' → '005930', 'Q123456' → '123456'."""
    if raw.startswith("A") or raw.startswith("Q"):
        return raw[1:]
    return raw


def get_condition_list() -> list[dict]:
    """
    ka10171 — 조건검색 목록 조회.
    반환: [{"seq": "0", "name": "조건식명"}, ...]
    """
    body = _ws_call("ka10171", {"trnm": "CNSRLST"})
    data = body.get("data", [])
    results = []
    for item in data:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            results.append({"seq": str(item[0]).strip(), "name": str(item[1]).strip()})
    return results


def run_condition(seq: str, realtime: bool = False) -> list[dict]:
    """
    ka10172 (일반) / ka10173 (실시간+일반) — 조건검색 실행.
    realtime=True 면 실시간 편입/이탈도 같이 수신 대상이 됨.
    반환: [{"code": "005930", "name": "삼성전자"}, ...]
    """
    api_id = "ka10173" if realtime else "ka10172"
    body = _ws_call(api_id, {
        "trnm": "CNSRREQ",
        "seq": str(seq),
        "search_type": "1" if realtime else "0",
        "stex_tp": "K",
        "cont_yn": "N",
        "next_key": "",
    })
    data = body.get("data", [])
    results = []
    for item in data:
        if isinstance(item, dict):
            code = _parse_condition_code(item.get("9001") or item.get("jmcode", ""))
            name = item.get("302", "")
            if code:
                results.append({"code": code, "name": name})
    return results


def stop_condition(seq: str) -> dict:
    """ka10174 — 조건검색 실시간 해제."""
    return _ws_call("ka10174", {"trnm": "CNSRCLR", "seq": str(seq)})


class ConditionRealtimeMonitor:
    """
    ka10173 실시간 조건검색 WebSocket 지속 연결.
    별도 스레드에서 돌며, 편입/이탈 이벤트를 콜백으로 전달.
    """

    def __init__(self):
        self.ws = None
        self._thread = None
        self._callbacks: dict[str, callable] = {}
        self._lock = threading.Lock()
        self._running = False

    def start(self):
        """모니터링 스레드 시작."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._running = True
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            logger.info("ConditionRealtimeMonitor 스레드 시작")

    def stop(self):
        with self._lock:
            self._running = False
            if self.ws:
                self.ws.close()
                self.ws = None

    def _run(self):
        import json
        import websocket as _ws

        def on_message(ws, message):
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                return
            self._handle_message(data)

        def on_open(ws):
            logger.info("조건검색 실시간 WebSocket 연결됨")
            with self._lock:
                for seq in self._callbacks:
                    ws.send(json.dumps({
                        "trnm": "CNSRREQ",
                        "seq": seq,
                        "search_type": "1",
                        "stex_tp": "K",
                    }))

        def on_close(ws, close_status_code, close_msg):
            logger.info("조건검색 WebSocket 종료 (%s)", close_status_code)

        def on_error(ws, error):
            logger.warning("조건검색 WebSocket 오류: %s", error)

        ws_url = f"{_HOST.replace('https', 'wss')}:10000/api/dostk/websocket"
        headers = [
            f"authorization: Bearer {get_token()}",
            "api-id: ka10173",
        ]

        while self._running:
            try:
                self.ws = _ws.WebSocketApp(
                    ws_url,
                    header=headers,
                    on_open=on_open,
                    on_message=on_message,
                    on_close=on_close,
                    on_error=on_error,
                )
                self.ws.run_forever(ping_interval=30, ping_timeout=10)
            except Exception as e:
                logger.error("ConditionRealtimeMonitor 오류: %s", e)
            if self._running:
                _time.sleep(5)

    def _handle_message(self, data: dict):
        """실시간 메시지 처리."""
        items = data.get("data", [])
        for item in items:
            trnm = item.get("trnm")
            if trnm != "REAL":
                continue
            values = item.get("values", {})
            seq = values.get("841", "")
            code = _parse_condition_code(values.get("9001", ""))
            action = values.get("843", "")  # I=편입, D=이탈
            if seq and code and seq in self._callbacks:
                try:
                    self._callbacks[seq](code, action, values)
                except Exception as e:
                    logger.error("조건검색 콜백 오류 (%s/%s): %s", seq, code, e)

    def register(self, seq: str, callback: callable):
        """seq(조건식번호)에 대한 콜백 등록."""
        import json
        with self._lock:
            self._callbacks[seq] = callback
        if self.ws and self.ws.sock and self.ws.sock.connected:
            self.ws.send(json.dumps({
                "trnm": "CNSRREQ",
                "seq": str(seq),
                "search_type": "1",
                "stex_tp": "K",
            }))

    def unregister(self, seq: str):
        """seq 구독 해제."""
        with self._lock:
            self._callbacks.pop(seq, None)


# ═════════════════════════════════════════
# 실시간 시세 (0B, 0C, 0D, 0H, 1h 등) — WebSocket
# ═════════════════════════════════════════

class RealtimePriceMonitor:
    """
    실시간 시세 WebSocket 지속 연결.
    하나의 연결로 다수 종목/다수 타입(0B, 0D, 1h 등) 동시 구독.
    """

    def __init__(self):
        self.ws = None
        self._thread = None
        self._callbacks: dict[str, list[callable]] = {}  # "code_type" -> [callbacks]
        self._lock = threading.Lock()
        self._running = False
        self._pending: list[dict] = []  # 연결 전 대기 구독 목록

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._running = True
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            logger.info("RealtimePriceMonitor 스레드 시작")

    def stop(self):
        with self._lock:
            self._running = False
            if self.ws:
                self.ws.close()
                self.ws = None

    def _run(self):
        import json
        import websocket as _ws

        def on_message(ws, message):
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                return
            self._handle_message(data)

        def on_open(ws):
            logger.info("실시간 시세 WebSocket 연결됨")
            with self._lock:
                for req in self._pending:
                    ws.send(json.dumps(req))
                self._pending = []

        ws_url = f"{_HOST.replace('https', 'wss')}:10000/api/dostk/websocket"
        headers = [
            f"authorization: Bearer {get_token()}",
            "api-id: 0B",
        ]

        while self._running:
            try:
                self.ws = _ws.WebSocketApp(
                    ws_url,
                    header=headers,
                    on_open=on_open,
                    on_message=on_message,
                    on_error=lambda ws, e: logger.warning("실시간 시세 WS 오류: %s", e),
                    on_close=lambda ws, c, m: logger.info("실시간 시세 WS 종료 (%s)", c),
                )
                self.ws.run_forever(ping_interval=30, ping_timeout=10)
            except Exception as e:
                logger.error("RealtimePriceMonitor 오류: %s", e)
            if self._running:
                _time.sleep(5)

    def _handle_message(self, data: dict):
        trnm = data.get("trnm")
        if trnm != "REAL":
            return
        items = data.get("data", [])
        for item in items:
            rtype = item.get("type", "")
            code = item.get("item", "")
            values = item.get("values", {})
            key = f"{code}_{rtype}"
            with self._lock:
                cbs = self._callbacks.get(key, []).copy()
            for cb in cbs:
                try:
                    cb(code, rtype, values)
                except Exception as e:
                    logger.error("실시간 시세 콜백 오류 (%s/%s): %s", code, rtype, e)

    def subscribe(self, code: str, rtype: str, callback: callable):
        key = f"{code}_{rtype}"
        with self._lock:
            if key not in self._callbacks:
                self._callbacks[key] = []
            self._callbacks[key].append(callback)
            req = {
                "trnm": "REG",
                "grp_no": "1",
                "refresh": "0",
                "data": [{"item": code, "type": rtype}],
            }
            if self.ws and self.ws.sock and self.ws.sock.connected:
                self.ws.send(json.dumps(req))
            else:
                self._pending.append(req)

    def unsubscribe(self, code: str, rtype: str, callback: callable = None):
        key = f"{code}_{rtype}"
        with self._lock:
            if callback and key in self._callbacks:
                self._callbacks[key] = [cb for cb in self._callbacks[key] if cb is not callback]
                if not self._callbacks[key]:
                    del self._callbacks[key]
            else:
                self._callbacks.pop(key, None)
            req = {
                "trnm": "REMOVE",
                "grp_no": "1",
                "data": [{"item": code, "type": rtype}],
            }
            if self.ws and self.ws.sock and self.ws.sock.connected:
                self.ws.send(json.dumps(req))

    def unsubscribe_all(self):
        with self._lock:
            self._callbacks.clear()
            if self.ws and self.ws.sock and self.ws.sock.connected:
                self.ws.close()


# ═════════════════════════════════════════
# 수급 분석 (ka10008, ka10009, ka90004, ka10068)
# ═════════════════════════════════════════

def get_foreign_daily(code: str) -> list[dict]:
    """
    ka10008 — 외국인종목별매매동향 (일별).
    반환: [{date, close, change, volume, foreign_net, foreign_holdings, foreign_weight}, ...]
    """
    body = _call("ka10008", "/api/dostk/frgnistt", {"stk_cd": code})
    items = body.get("stk_frgnr", [])
    results = []
    for item in items:
        results.append({
            "date": item.get("dt", ""),
            "close": _parse_price(item.get("close_pric")),
            "change": _parse_int(item.get("pred_pre")),
            "volume": _parse_int(item.get("trde_qty")),
            "foreign_net": _parse_int(item.get("chg_qty")),
            "foreign_holdings": _parse_int(item.get("poss_stkcnt")),
            "foreign_weight": _parse_float(item.get("wght")),
        })
    return results


def get_inst_foreign_daily(code: str) -> dict:
    """
    ka10009 — 기관/외국인 종목별 일별 순매매.
    반환: {date, close, foreign_net, inst_net}
    """
    body = _call("ka10009", "/api/dostk/frgnistt", {"stk_cd": code})
    return {
        "date": body.get("date", ""),
        "close": _parse_price(body.get("close_pric")),
        "foreign_net": _parse_int(body.get("frgnr_daly_nettrde")),
        "inst_net": _parse_int(body.get("orgn_daly_nettrde")),
    }


_program_cache: dict | None = None
_program_ts: float = 0


def get_program_trading_daily(market: str = "P00101", stex: str = "3") -> list[dict]:
    """
    ka90004 — 프로그램매매현황 (종목별). 1시간 캐시.
    반환: [{code, name, price, buy_qty, buy_amt, sell_qty, sell_amt, net_amt, total_ratio}, ...]
    """
    global _program_cache, _program_ts
    if _program_cache and (_time.time() - _program_ts < 3600):
        return list(_program_cache.values())

    today = datetime.today().strftime("%Y%m%d")
    items = _call_all(
        "ka90004", "/api/dostk/stkinfo",
        {"dt": today, "mrkt_tp": market, "stex_tp": stex},
        list_key="stk_prm_trde_prst",
    )
    _program_cache = {}
    for item in items:
        code = item.get("stk_cd", "").strip()
        if code:
            _program_cache[code] = {
                "code": code,
                "name": item.get("stk_nm", "").strip(),
                "price": _parse_price(item.get("cur_prc")),
                "buy_qty": _parse_int(item.get("buy_cntr_qty")),
                "buy_amt": _parse_int(item.get("buy_cntr_amt")),
                "sell_qty": _parse_int(item.get("sel_cntr_qty")),
                "sell_amt": _parse_int(item.get("sel_cntr_amt")),
                "net_amt": _parse_int(item.get("netprps_prica")),
                "total_ratio": _parse_float(item.get("all_trde_rt")),
            }
    _program_ts = _time.time()
    logger.info("프로그램매매 캐시 로드: %d종목", len(_program_cache))
    return list(_program_cache.values())


def get_program_trading_for_code(code: str) -> dict | None:
    """특정 종목의 프로그램매매 데이터 반환."""
    get_program_trading_daily()
    return _program_cache.get(code)


# ═════════════════════════════════════════
# 계좌 관리 (kt00001, kt00005, kt00008, kt10003)
# ═════════════════════════════════════════

def get_deposit(detailed: bool = True) -> dict:
    """
    kt00001 — 예수금상세현황요청.
    반환: {"deposit": 예수금, "orderable": 주문가능금액, "uncleared": 미결제예수금}
    """
    body = _call("kt00001", "/api/dostk/acnt", {
        "qry_tp": "3" if detailed else "2"
    })
    return {
        "deposit": _parse_int(body.get("entr")),
        "orderable": _parse_int(body.get("profa_ch")),
        "bncr_orderable": _parse_int(body.get("bncr_profa_ch")),
        "uncleared": _parse_int(body.get("uncl_stk_amt")),
        "short_sellable": _parse_int(body.get("shrts_prica")),
    }


def get_account_balance(stex: str = "KRX") -> dict:
    """
    kt00005 — 체결잔고요청.
    반환: {"deposit": 예수금, "eval_total": 총평가, "pl_total": 총손익, "pl_rate": 총손익률, "holdings": [...]}
    """
    body = _call("kt00005", "/api/dostk/acnt", {"dmst_stex_tp": stex})
    holdings = []
    for item in body.get("stk_cntr_remn", []):
        holdings.append({
            "code": item.get("stk_cd", "").strip(),
            "name": item.get("stk_nm", "").strip(),
            "qty": _parse_int(item.get("cur_qty")),
            "price": _parse_price(item.get("cur_prc")),
            "avg_buy": _parse_price(item.get("buy_uv")),
            "settle_qty": _parse_int(item.get("setl_remn")),
        })
    return {
        "deposit": _parse_int(body.get("entr")),
        "deposit_d1": _parse_int(body.get("entr_d1")),
        "deposit_d2": _parse_int(body.get("entr_d2")),
        "eval_total": _parse_int(body.get("evlt_amt_tot")),
        "pl_total": _parse_int(body.get("tot_pl_tot")),
        "pl_rate": _parse_float(body.get("tot_pl_rt")),
        "holdings": holdings,
    }


def get_uncleared_orders() -> list[dict]:
    """
    kt00008 — 주문접수미체결내역조회요청.
    반환: [{seq, code, name, qty, price, amount}, ...]
    """
    body = _call("kt00008", "/api/dostk/acnt", {"strt_dcd_seq": "0000000"})
    items = body.get("acnt_nxdy_setl_frcs_p", [])
    results = []
    for item in items:
        results.append({
            "seq": item.get("seq", ""),
            "code": item.get("stk_cd", "").strip(),
            "name": item.get("stk_nm", "").strip(),
            "qty": _parse_int(item.get("qty")),
            "price": _parse_price(item.get("unp")),
            "amount": _parse_int(item.get("exct_amt")),
        })
    return results


def cancel_order(ord_no: str, code: str, qty: int, stex: str = "KRX") -> dict:
    """
    kt10003 — 주식 주문취소.
    반환: {"ord_no": 취소주문번호, "orig_ord_no": 원주문번호, "cancel_qty": 취소수량}
    """
    body = _call("kt10003", "/api/dostk/ordr", {
        "dmst_stex_tp": stex,
        "orig_ord_no": ord_no,
        "stk_cd": code,
        "cncl_qty": str(qty),
    })
    return {
        "ord_no": body.get("ord_no", ""),
        "orig_ord_no": body.get("base_orig_ord_no", ""),
        "cancel_qty": _parse_int(body.get("cncl_qty")),
    }


_securities_loan_cache: dict | None = None
_securities_loan_ts: float = 0


def get_securities_loan_daily(start_dt: str = None, end_dt: str = None) -> list[dict]:
    """
    ka10068 — 대차거래추이 (시장 전체 일별).
    반환: [{date, loan_qty, repay_qty, net_qty, balance_qty, balance_amt}, ...]
    """
    global _securities_loan_cache, _securities_loan_ts
    if _securities_loan_cache and (_time.time() - _securities_loan_ts < 3600):
        return _securities_loan_cache

    if not end_dt:
        end_dt = datetime.today().strftime("%Y%m%d")
    if not start_dt:
        start_dt = (datetime.today() - timedelta(days=30)).strftime("%Y%m%d")

    items = _call_all(
        "ka10068", "/api/dostk/slb",
        {"strt_dt": start_dt, "end_dt": end_dt, "all_tp": "1"},
        list_key="dbrt_trde_trnsn",
    )
    results = []
    for item in items:
        results.append({
            "date": item.get("dt", ""),
            "loan_qty": _parse_int(item.get("dbrt_trde_cntrcnt")),
            "repay_qty": _parse_int(item.get("dbrt_trde_rpy")),
            "net_qty": _parse_int(item.get("dbrt_trde_irds")),
            "balance_qty": _parse_int(item.get("rmnd")),
            "balance_amt": _parse_int(item.get("remn_amt")),
        })
    _securities_loan_cache = results
    _securities_loan_ts = _time.time()
    logger.info("대차거래 추이 로드: %d일", len(results))
    return results


# ═════════════════════════════════════════
# 고빈도 차트 (ka10079~ka10083)
# ═════════════════════════════════════════

def get_tick_chart(code: str, tick_unit: str = "1") -> list[dict]:
    """
    ka10079 — 틱차트.
    반환: [{time, open, high, low, close, volume}, ...]
    """
    items = _call_all(
        "ka10079", "/api/dostk/chart",
        {"stk_cd": code, "tic_scope": tick_unit, "upd_stkpc_tp": "1"},
        list_key="stk_tic_chart_qry",
    )
    rows = []
    for item in items:
        rows.append({
            "time": item.get("cntr_tm", ""),
            "open": _parse_price(item.get("open_pric")),
            "high": _parse_price(item.get("high_pric")),
            "low": _parse_price(item.get("low_pric")),
            "close": _parse_price(item.get("cur_prc")),
            "volume": _parse_int(item.get("trde_qty")),
        })
    return rows


def get_minute_chart(code: str, min_unit: str = "1", base_dt: str = None) -> list[dict]:
    """
    ka10080 — 분봉차트.
    반환: [{time, open, high, low, close, volume}, ...]
    """
    if not base_dt:
        base_dt = datetime.today().strftime("%Y%m%d")
    items = _call_all(
        "ka10080", "/api/dostk/chart",
        {"stk_cd": code, "tic_scope": min_unit, "upd_stkpc_tp": "1", "base_dt": base_dt},
        list_key="stk_min_pole_chart_qry",
    )
    rows = []
    for item in items:
        rows.append({
            "time": item.get("cntr_tm", ""),
            "open": _parse_price(item.get("open_pric")),
            "high": _parse_price(item.get("high_pric")),
            "low": _parse_price(item.get("low_pric")),
            "close": _parse_price(item.get("cur_prc")),
            "volume": _parse_int(item.get("trde_qty")),
        })
    return rows


def get_minute_chart_page(
    code: str,
    min_unit: str = "1",
    base_dt: str = None,
    *,
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[list[dict], str, str]:
    """
    ka10080 minute chart single page.

    `get_minute_chart()` follows every continuation page, which is too slow for
    T+1 09:00~10:00 checks. The first page for a base date already contains
    that day's morning candles, so strict backtests can use this bounded call.
    Returns: (rows, cont_yn, next_key).
    """
    if not base_dt:
        base_dt = datetime.today().strftime("%Y%m%d")
    body = _call(
        "ka10080",
        "/api/dostk/chart",
        {"stk_cd": code, "tic_scope": min_unit, "upd_stkpc_tp": "1", "base_dt": base_dt},
        cont_yn=cont_yn,
        next_key=next_key,
    )
    items = body.get("stk_min_pole_chart_qry", [])
    rows = []
    for item in items:
        rows.append({
            "time": item.get("cntr_tm", ""),
            "open": _parse_price(item.get("open_pric")),
            "high": _parse_price(item.get("high_pric")),
            "low": _parse_price(item.get("low_pric")),
            "close": _parse_price(item.get("cur_prc")),
            "volume": _parse_int(item.get("trde_qty")),
        })
    return rows, str(body.get("cont-yn") or "N"), str(body.get("next-key") or "")


def get_weekly_chart(code: str, weeks: int = 50) -> list[dict]:
    """
    ka10082 — 주봉차트.
    반환: [{date, open, high, low, close, volume}, ...]
    """
    base_dt = datetime.today().strftime("%Y%m%d")
    items = _call_all(
        "ka10082", "/api/dostk/chart",
        {"stk_cd": code, "base_dt": base_dt, "upd_stkpc_tp": "1"},
        list_key="stk_stk_pole_chart_qry",
    )
    rows = []
    for item in items:
        rows.append({
            "date": item.get("dt", ""),
            "open": _parse_price(item.get("open_pric")),
            "high": _parse_price(item.get("high_pric")),
            "low": _parse_price(item.get("low_pric")),
            "close": _parse_price(item.get("cur_prc")),
            "volume": _parse_int(item.get("trde_qty")),
        })
    return rows[-weeks:]


def get_monthly_chart(code: str, months: int = 12) -> list[dict]:
    """
    ka10083 — 월봉차트.
    반환: [{date, open, high, low, close, volume}, ...]
    """
    base_dt = datetime.today().strftime("%Y%m%d")
    items = _call_all(
        "ka10083", "/api/dostk/chart",
        {"stk_cd": code, "base_dt": base_dt, "upd_stkpc_tp": "1"},
        list_key="stk_mth_pole_chart_qry",
    )
    rows = []
    for item in items:
        rows.append({
            "date": item.get("dt", ""),
            "open": _parse_price(item.get("open_pric")),
            "high": _parse_price(item.get("high_pric")),
            "low": _parse_price(item.get("low_pric")),
            "close": _parse_price(item.get("cur_prc")),
            "volume": _parse_int(item.get("trde_qty")),
        })
    return rows[-months:]


def chart_to_df(rows: list[dict], time_col: str = "time"):
    """차트 데이터를 pandas DataFrame으로 변환."""
    import pandas as pd
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    if time_col in df.columns:
        if time_col == "time" and df["time"].astype(str).str.len().iloc[0] == 14:
            # YYYYMMDDHHMMSS
            df.index = pd.to_datetime(df["time"], format="%Y%m%d%H%M%S")
        else:
            df.index = pd.to_datetime(df[time_col], format="%Y%m%d")
        df = df[["open", "high", "low", "close", "volume"]]
        df.columns = ["Open", "High", "Low", "Close", "Volume"]
    return df
