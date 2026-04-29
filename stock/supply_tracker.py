# stock/supply_tracker.py
# 수급 추적 + 역전 감지 엔진
#
# 사용:
#   1. get_supply_snapshot(code) → 종합 수급 스냅샷
#   2. detect_reversal(code)     → 외국인/기관/프로그램 방향 전환 감지
#   3. detect_combo(code)        → 삼중 매수 콤보 감지
#   4. poll_supply(codes, interval=300) → 백그라운드 폴링 (scheduler에서 호출)

import logging
import time as _time
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.supply_tracker")
_KIWOOM_SKIP_LOGGED: set[str] = set()

# 시계열 저장 (in-memory)
_supply_history: dict[str, list[dict]] = {}  # code -> [{ts, foreign, inst, program}, ...]
_MAX_HISTORY = 20


def _kiwoom_ready(feature: str) -> bool:
    if kw.is_configured():
        return True
    if feature not in _KIWOOM_SKIP_LOGGED:
        logger.info("키움 API 미설정 — %s 스킵", feature)
        _KIWOOM_SKIP_LOGGED.add(feature)
    return False


def _add_history(code: str, snapshot: dict):
    if code not in _supply_history:
        _supply_history[code] = []
    _supply_history[code].append(snapshot)
    _supply_history[code] = _supply_history[code][-_MAX_HISTORY:]


def get_supply_snapshot(code: str) -> dict:
    """종목별 종합 수급 스냅샷 (ka10009 + ka90004)."""
    result = {
        "code": code,
        "ts": _time.time(),
        "foreign_net": 0,
        "inst_net": 0,
        "program_net": 0,
    }
    if not _kiwoom_ready("수급 스냅샷 조회"):
        _add_history(code, result)
        return result

    try:
        data = kw.get_inst_foreign_daily(code)
        result["foreign_net"] = data.get("foreign_net", 0)
        result["inst_net"] = data.get("inst_net", 0)
        result["date"] = data.get("date", "")
    except Exception as e:
        logger.warning("ka10009 조회 실패 (%s): %s", code, e)

    try:
        prog = kw.get_program_trading_for_code(code)
        if prog:
            result["program_net"] = prog.get("net_amt", 0)
    except Exception as e:
        logger.warning("ka90004 조회 실패 (%s): %s", code, e)

    _add_history(code, result)
    return result


def detect_reversal(code: str) -> dict | None:
    """
    수급 역전 감지.
    반환: {'type': 'foreign'|'inst'|'program', 'from': ..., 'to': ..., 'strength': ...} 또는 None
    """
    hist = _supply_history.get(code, [])
    if len(hist) < 2:
        return None

    prev = hist[-2]
    curr = hist[-1]

    # 외국인 역전: 매도 → 매수
    if prev["foreign_net"] < 0 and curr["foreign_net"] > 0:
        return {
            "code": code,
            "type": "foreign",
            "from": prev["foreign_net"],
            "to": curr["foreign_net"],
            "strength": curr["foreign_net"] - prev["foreign_net"],
        }

    # 기관 역전
    if prev["inst_net"] < 0 and curr["inst_net"] > 0:
        return {
            "code": code,
            "type": "inst",
            "from": prev["inst_net"],
            "to": curr["inst_net"],
            "strength": curr["inst_net"] - prev["inst_net"],
        }

    # 프로그램 역전
    if prev["program_net"] < 0 and curr["program_net"] > 0:
        return {
            "code": code,
            "type": "program",
            "from": prev["program_net"],
            "to": curr["program_net"],
            "strength": curr["program_net"] - prev["program_net"],
        }

    return None


def detect_combo(code: str) -> dict | None:
    """
    삼중 매수 콤보 감지 (외국인 + 기관 + 프로그램 동시 매수).
    """
    hist = _supply_history.get(code, [])
    if not hist:
        return None

    curr = hist[-1]
    if curr["foreign_net"] > 0 and curr["inst_net"] > 0 and curr["program_net"] > 0:
        return {
            "code": code,
            "type": "triple_buy",
            "foreign": curr["foreign_net"],
            "inst": curr["inst_net"],
            "program": curr["program_net"],
        }
    return None


def poll_supply(codes: list[str], alert_callback: callable = None) -> list[dict]:
    """
    여러 종목의 수급을 한 번에 폴리하고, 역전/콤보 이벤트 수집.
    scheduler에서 5분마다 호출.
    """
    events = []
    for code in codes:
        try:
            get_supply_snapshot(code)
            rev = detect_reversal(code)
            if rev:
                events.append(rev)
                logger.info("수급 역전 감지! %s: %s %d → %d",
                            code, rev["type"], rev["from"], rev["to"])
                if alert_callback:
                    alert_callback(rev)

            combo = detect_combo(code)
            if combo:
                events.append(combo)
                logger.info("삼중 매수 콤보! %s: 외국인=%d 기관=%d 프로그램=%d",
                            code, combo["foreign"], combo["inst"], combo["program"])
                if alert_callback:
                    alert_callback(combo)
        except Exception as e:
            logger.warning("수급 폴리 실패 (%s): %s", code, e)
    return events
