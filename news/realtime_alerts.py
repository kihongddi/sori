from __future__ import annotations

import asyncio
import json
import logging
import time as _time_module
from datetime import datetime, time, timedelta
from functools import lru_cache, partial
from pathlib import Path
from typing import Callable

import pytz
from telegram.ext import ContextTypes

from news.ops_guardrails import ops_inc
from telegram_bot.sender import send_message
from utils.market_calendar import is_market_day

logger = logging.getLogger("sori.scheduler.realtime_alerts")

_KST = pytz.timezone("Asia/Seoul")
_WEEKDAYS = (0, 1, 2, 3, 4)
REALTIME_INTERVAL_SECONDS = 120
_REALTIME_ALERT_STATE_PATH = Path("data/realtime_alert_state.json")

# Archived on 2026-06-09: keep the code available, but stop sending these
# lower-priority Telegram alerts until the user wants them back.
ENABLE_ETF_NAV_ALERTS = False
ENABLE_FEAR_VOLATILITY_ALERTS = False

# ETF: 여전히 잦은 편 → 상위 1개만, 약한 괴리(info)는 알림 생략, 쿨다운 연장
_REALTIME_ETF_TOP_N = 1
_REALTIME_ETF_COOLDOWN_MULT = 6.0
_REALTIME_ETF_MIN_GAP_PCT_ABS = 3.0
_REALTIME_ETF_MAX_ALERTS_PER_DAY = 2
# 실시간 잡은 2분마다 돌지만, 무거운 키움 스캔은 TTL/분할로 숨을 쉬게 한다.
_REALTIME_ETF_SCAN_INTERVAL_SEC = 180
_REALTIME_LOAN_CACHE_TTL_SEC = 900
_REALTIME_FEAR_SCAN_INTERVAL_SEC = 240
_REALTIME_SHORT_SQ_SCAN_INTERVAL_SEC = 900
# 공포: 한 번에 50종을 모두 분석하지 않고 작은 묶음으로 회전 스캔한다.
_REALTIME_FEAR_LOAN_N = 40
_REALTIME_FEAR_BATCH_SIZE = 8
_REALTIME_FEAR_Z_MIN = 2.5
_REALTIME_FEAR_MAX_PER_TICK = 2
_REALTIME_SHORT_SQ_SCAN_LIMIT = 20

_alert_last_sent: dict[str, datetime] = {}
_alert_daily_count: dict[str, dict[str, int]] = {}
_alert_state_loaded = False
_realtime_cache: dict[str, tuple[float, object]] = {}
_realtime_last_scan: dict[str, datetime] = {}
_realtime_fear_cursor: int = 0
_realtime_alert_running: bool = False


def _run_sync(func, *args):
    """동기 함수를 executor에서 실행 (이벤트 루프 블로킹 방지)."""
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(None, func, *args)


@lru_cache(maxsize=4096)
def _is_nxt_code(code: str) -> bool:
    try:
        from stock.data import is_nxt_eligible
        return bool(is_nxt_eligible(code))
    except Exception:
        return False


def _market_tag(name: str = "", code: str = "", payload: dict | None = None) -> str:
    payload = payload or {}
    code_s = str(code or "").strip()
    th = payload.get("trading_hours")
    if isinstance(th, dict) and "nxt" in th:
        if bool(th.get("nxt")):
            return "[NXT]"
        if code_s and _is_nxt_code(code_s):
            return "[NXT]"
        return "[KRX]"
    if code_s and _is_nxt_code(code_s):
        return "[NXT]"
    if payload.get("market_tag") in ("[NXT]", "[KRX]"):
        return str(payload.get("market_tag"))
    return "[KRX]"


async def _run_realtime_cached(cache_key: str, ttl_sec: int, func: Callable, *args):
    """무거운 실시간 스캔 결과를 짧게 재사용해 키움 API 호출량을 줄인다."""
    now_mono = _time_module.monotonic()
    cached = _realtime_cache.get(cache_key)
    if cached and now_mono - cached[0] < ttl_sec:
        ops_inc("realtime_cache_hit")
        return cached[1]

    value = await _run_sync(func, *args)
    _realtime_cache[cache_key] = (now_mono, value)
    ops_inc("realtime_cache_miss")
    return value


def _is_realtime_scan_due(bucket: str, now: datetime, interval_sec: int) -> bool:
    """각 실시간 하위 스캔별 최소 간격을 둬 한 틱에 모든 일을 몰지 않는다."""
    last = _realtime_last_scan.get(bucket)
    if last and (now - last).total_seconds() < interval_sec:
        return False
    _realtime_last_scan[bucket] = now
    return True


def _next_realtime_fear_batch(loans: list[dict]) -> list[dict]:
    """대차 상위 후보를 작은 묶음으로 나눠 다음 틱에서 이어서 본다."""
    global _realtime_fear_cursor
    if not loans:
        return []

    pool = list(loans[:_REALTIME_FEAR_LOAN_N])
    if not pool:
        return []
    if len(pool) <= _REALTIME_FEAR_BATCH_SIZE:
        _realtime_fear_cursor = 0
        return pool

    start = _realtime_fear_cursor % len(pool)
    end = start + _REALTIME_FEAR_BATCH_SIZE
    batch = pool[start:end]
    if len(batch) < _REALTIME_FEAR_BATCH_SIZE:
        batch.extend(pool[: _REALTIME_FEAR_BATCH_SIZE - len(batch)])
    _realtime_fear_cursor = (start + _REALTIME_FEAR_BATCH_SIZE) % len(pool)
    return batch


def _load_realtime_alert_state() -> None:
    global _alert_state_loaded, _alert_last_sent, _alert_daily_count
    if _alert_state_loaded:
        return
    _alert_state_loaded = True
    if not _REALTIME_ALERT_STATE_PATH.exists():
        return
    try:
        data = json.loads(_REALTIME_ALERT_STATE_PATH.read_text(encoding="utf-8"))
        raw_last = data.get("last_sent", {}) if isinstance(data, dict) else {}
        raw_daily = data.get("daily_count", {}) if isinstance(data, dict) else {}
        if isinstance(raw_daily, dict):
            for bucket, by_day in raw_daily.items():
                if isinstance(by_day, dict):
                    _alert_daily_count[str(bucket)] = {
                        str(day): int(cnt) for day, cnt in by_day.items()
                    }
        if isinstance(raw_last, dict):
            for key, ts in raw_last.items():
                try:
                    dt = datetime.fromisoformat(str(ts))
                    if dt.tzinfo is None:
                        dt = _KST.localize(dt)
                    else:
                        dt = dt.astimezone(_KST)
                    _alert_last_sent[str(key)] = dt
                except Exception:
                    continue
    except Exception as e:
        logger.warning("realtime alert state 로드 실패: %s", e)


def _save_realtime_alert_state() -> None:
    try:
        _REALTIME_ALERT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": datetime.now(tz=_KST).isoformat(),
            "last_sent": {k: v.isoformat() for k, v in _alert_last_sent.items()},
            "daily_count": _alert_daily_count,
        }
        _REALTIME_ALERT_STATE_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("realtime alert state 저장 실패: %s", e)


# 신호 중요도별 쿨다운(분)
_COOLDOWN_BY_IMPORTANCE = {
    "strong": 7,   # 강신호/급변
    "normal": 15,  # 일반 신호
    "info": 30,    # 정보성
}


def _get_importance_by_etf_gap(gap_pct_abs: float, threshold: float) -> str:
    if gap_pct_abs >= threshold * 2.0:
        return "strong"
    if gap_pct_abs >= threshold * 1.3:
        return "normal"
    return "info"


def _get_importance_by_fear_z(z_score: float) -> str:
    if z_score >= 4.5:
        return "strong"
    if z_score >= 3.5:
        return "normal"
    return "info"


def _get_importance_by_squeeze(change_pct: float, volume_ratio: float) -> str:
    if change_pct >= 10 or volume_ratio >= 5:
        return "strong"
    if change_pct >= 5 or volume_ratio >= 3:
        return "normal"
    return "info"


def _should_alert(key: str, now: datetime, cooldown_minutes: int) -> bool:
    """동일 알림은 쿨다운 시간 동안 중복 전송 방지."""
    _load_realtime_alert_state()
    last = _alert_last_sent.get(key)
    if not last:
        return True
    return (now - last) > timedelta(minutes=cooldown_minutes)


def _today_key(now: datetime) -> str:
    return now.strftime("%Y-%m-%d")


def _daily_count(bucket: str, now: datetime) -> int:
    _load_realtime_alert_state()
    return int(_alert_daily_count.get(bucket, {}).get(_today_key(now), 0))


def _inc_daily_count(bucket: str, now: datetime) -> None:
    _load_realtime_alert_state()
    day = _today_key(now)
    box = _alert_daily_count.setdefault(bucket, {})
    box[day] = int(box.get(day, 0)) + 1
    _save_realtime_alert_state()


def _already_alerted_today(key: str, now: datetime) -> bool:
    """재시작/상태누락 상황에서도 '종목당 하루 1회'를 강제."""
    _load_realtime_alert_state()
    last = _alert_last_sent.get(key)
    if not last:
        return False
    return last.astimezone(_KST).date() == now.date()


async def job_realtime_alerts(context: ContextTypes.DEFAULT_TYPE):
    """
    2분마다 실행 — 장중(08:00~20:00) 평일에만 동작.
    1) ETF NAV: archived/disabled, kept here for easy restore
    2) 공포지수: archived/disabled, kept here for easy restore
    3) 쇼트 스퀴즈: 15분 간격, 대차 캐시 재사용 + 후보 수 제한
    """
    global _realtime_alert_running
    if _realtime_alert_running:
        ops_inc("realtime_overlap_skip")
        logger.info("job_realtime_alerts 스킵: 이전 실행이 아직 진행 중")
        return

    _realtime_alert_running = True
    started = _time_module.monotonic()
    now = datetime.now(tz=_KST)
    try:
        logger.info("[로컬] job_realtime_alerts 시작")
        if now.weekday() not in _WEEKDAYS:
            return
        if not is_market_day(now):
            return
        if not (time(8, 0) <= now.time() <= time(20, 0)):
            return

        loans: list[dict] | None = None

        # 1. ETF NAV 괴리율: 별도 최소 간격을 두고 스캔한다.
        if ENABLE_ETF_NAV_ALERTS and _is_realtime_scan_due("etf", now, _REALTIME_ETF_SCAN_INTERVAL_SEC):
            try:
                from stock.etf_nav import scan_etf_arbitrage
                etfs = await _run_realtime_cached("etf_arbitrage", 60, scan_etf_arbitrage)
                for etf in list(etfs or [])[:_REALTIME_ETF_TOP_N]:
                    key = f"etf:{etf['code']}"
                    gap_abs = abs(float(etf.get("gap_pct", 0) or 0))
                    threshold = float(etf.get("threshold", 1.0) or 1.0)
                    level = _get_importance_by_etf_gap(gap_abs, threshold)
                    if level != "strong":
                        continue
                    if gap_abs < _REALTIME_ETF_MIN_GAP_PCT_ABS:
                        continue
                    if _daily_count("etf", now) >= _REALTIME_ETF_MAX_ALERTS_PER_DAY:
                        break
                    cooldown = max(
                        180,
                        int(_COOLDOWN_BY_IMPORTANCE[level] * _REALTIME_ETF_COOLDOWN_MULT + 0.5),
                    )
                    if _should_alert(key, now, cooldown):
                        await _run_sync(send_message,
                            f"[알림] ETF NAV 괴리율 ({etf['threshold']:.1f}% 기준, {level}, {cooldown}분 쿨다운)\n"
                            f"{etf['name']}({etf['code']}) | {etf['direction']}\n"
                            f"현재가: {etf['price']:,}원 | NAV: {etf['nav']:,}원 | 괴리율: {etf['gap_pct']:+.2f}%"
                        )
                        _alert_last_sent[key] = now
                        _inc_daily_count("etf", now)
                        _save_realtime_alert_state()
            except Exception as e:
                logger.warning("ETF 알림 오류: %s", e)

        # 2. 공포지수: 대차 리스트는 15분 캐시, 분석은 8종씩 회전.
        if ENABLE_FEAR_VOLATILITY_ALERTS and _is_realtime_scan_due("fear", now, _REALTIME_FEAR_SCAN_INTERVAL_SEC):
            try:
                from stock.short_squeeze import get_securities_loan_by_stock, analyze_fear_index
                loans = await _run_realtime_cached(
                    "securities_loan_by_stock",
                    _REALTIME_LOAN_CACHE_TTL_SEC,
                    get_securities_loan_by_stock,
                )
                alerted = 0
                for s in _next_realtime_fear_batch(list(loans or [])):
                    analysis = await _run_sync(analyze_fear_index, s["code"])
                    if analysis.get("z_score", 0) < _REALTIME_FEAR_Z_MIN:
                        continue
                    key = f"fear:{s['code']}"
                    z = float(analysis.get("z_score", 0) or 0)
                    level = _get_importance_by_fear_z(z)
                    cooldown = _COOLDOWN_BY_IMPORTANCE[level]
                    if _daily_count(key, now) >= 1 or _already_alerted_today(key, now):
                        continue
                    if _should_alert(key, now, cooldown):
                        label = "폭발" if z >= 3.0 else "주의"
                        await _run_sync(send_message,
                            f"[알림] 공포/변동성 {label} (Z-Score, {level}, {cooldown}분 쿨다운)\n"
                            f"{_market_tag(s.get('name',''), s.get('code',''), s)} {s['name']}({s['code']}) | Z-Score: {analysis['z_score']}\n"
                            f"ATR(20): {analysis['atr_20']:,}원 | 당일TR: {analysis['today_tr']:,}원\n"
                            f"신호: {analysis['signal']}"
                        )
                        _alert_last_sent[key] = now
                        _inc_daily_count(key, now)
                        _save_realtime_alert_state()
                        alerted += 1
                        if alerted >= _REALTIME_FEAR_MAX_PER_TICK:
                            break
            except Exception as e:
                logger.warning("공포지수 알림 오류: %s", e)

        # 3. 쇼트 스퀴즈 후보: 15분 간격 + 대차 캐시 재사용 + 후보 20종 제한.
        if _is_realtime_scan_due("short_squeeze", now, _REALTIME_SHORT_SQ_SCAN_INTERVAL_SEC):
            try:
                from stock.short_squeeze import get_securities_loan_by_stock, get_short_squeeze_candidates
                if loans is None:
                    loans = await _run_realtime_cached(
                        "securities_loan_by_stock",
                        _REALTIME_LOAN_CACHE_TTL_SEC,
                        get_securities_loan_by_stock,
                    )
                candidates = await _run_sync(
                    partial(
                        get_short_squeeze_candidates,
                        top_n=3,
                        loan_stocks=list(loans or []),
                        scan_limit=_REALTIME_SHORT_SQ_SCAN_LIMIT,
                    )
                )
                for c in candidates:
                    if _daily_count("sq", now) >= 2:
                        break
                    key = f"sq:{c['code']}"
                    change_pct = float(c.get("change_pct", 0) or 0)
                    volume_ratio = float(c.get("volume_ratio", 0) or 0)
                    level = _get_importance_by_squeeze(change_pct, volume_ratio)
                    if level != "strong":
                        continue
                    if change_pct < 8.0 or volume_ratio < 4.0:
                        continue
                    cooldown = max(180, _COOLDOWN_BY_IMPORTANCE[level] * 4)
                    if _should_alert(key, now, cooldown):
                        await _run_sync(send_message,
                            f"[알림] 쇼트 스퀴즈 후보 (3조건, {level}, {cooldown}분 쿨다운)\n"
                            f"{_market_tag(c.get('name',''), c.get('code',''), c)} {c['name']}({c['code']}) | +{c['change_pct']}% | 거래량 {c['volume_ratio']}x\n"
                            f"대차잔고: {c['balance_qty']:,}주 | 공매도: {c.get('shorts_qty', 0):,}주"
                        )
                        _alert_last_sent[key] = now
                        _inc_daily_count("sq", now)
                        _save_realtime_alert_state()
            except Exception as e:
                logger.warning("숏스퀴즈 알림 오류: %s", e)
    finally:
        elapsed = _time_module.monotonic() - started
        if elapsed > REALTIME_INTERVAL_SECONDS:
            ops_inc("realtime_slow_tick")
            logger.warning("job_realtime_alerts 느린 실행: %.1f초", elapsed)
        else:
            logger.info("job_realtime_alerts 완료: %.1f초", elapsed)
        _realtime_alert_running = False
