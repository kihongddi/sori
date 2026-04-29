# stock/condition_search.py
# HTS 조건식 REST(WebSocket) 연동
#
# 흐름:
#   1. get_conditions()       — HTS 조건식 목록 조회 (ka10171)
#   2. scan_condition(seq)    — 특정 조건식 일회성 실행 (ka10172)
#   3. watch_condition(seq)   — 실시간 모니터링 시작 (ka10173)
#   4. unwatch_condition(seq) — 실시간 해제 (ka10174)

import logging
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.condition_search")
_KIWOOM_SKIP_LOGGED: set[str] = set()


def _kiwoom_ready(feature: str) -> bool:
    if kw.is_configured():
        return True
    if feature not in _KIWOOM_SKIP_LOGGED:
        logger.info("키움 API 미설정 — %s 스킵", feature)
        _KIWOOM_SKIP_LOGGED.add(feature)
    return False

_RISK_KEYWORDS = {
    "유상증자", "유증", "오너리스크", "불법", "조사", "압수수색",
    "회생", "파산", "손실", "적자", "분식회계", "배임", "횡령",
    "감사보고", "제재", "소송", "배상", "청구", "상장폐지", "퇴출",
}


def get_conditions() -> list[dict]:
    """HTS 조건식 목록 조회. 반환: [{"seq": "0", "name": "조건식명"}, ...]"""
    if not _kiwoom_ready("조건식 목록 조회"):
        return []

    try:
        return kw.get_condition_list()
    except Exception as e:
        logger.error("조건식 목록 조회 실패: %s", e)
        return []


def scan_condition(seq: str) -> list[dict]:
    """특정 조건식 일회성 실행. 반환: [{"code": "005930", "name": "삼성전자"}, ...]"""
    if not _kiwoom_ready("조건검색 실행"):
        return []

    try:
        return kw.run_condition(seq, realtime=False)
    except Exception as e:
        logger.error("조건검색 실행 실패 (seq=%s): %s", seq, e)
        return []


def watch_condition(seq: str, name: str = "", callback: callable = None):
    """실시간 조건검색 등록. 편입/이탈 이벤트 발생 시 callback(code, action, values) 호출."""
    if not _kiwoom_ready("실시간 조건검색 등록"):
        return None

    if not hasattr(kw, "_condition_monitor"):
        kw._condition_monitor = kw.ConditionRealtimeMonitor()
        kw._condition_monitor.start()

    def _default_callback(code: str, action: str, values: dict):
        if action == "I":
            logger.info("조건검색 편입 [%s]: %s", name or seq, code)
        elif action == "D":
            logger.info("조건검색 이탈 [%s]: %s", name or seq, code)

    cb = callback if callback else _default_callback
    kw._condition_monitor.register(seq, cb)
    logger.info("실시간 조건검색 등록 완료: seq=%s, name=%s", seq, name or seq)


def unwatch_condition(seq: str):
    """실시간 조건검색 해제."""
    if not _kiwoom_ready("실시간 조건검색 해제"):
        return None

    if hasattr(kw, "_condition_monitor"):
        kw._condition_monitor.unregister(seq)
    try:
        kw.stop_condition(seq)
        logger.info("실시간 조건검색 해제 완료: seq=%s", seq)
    except Exception as e:
        logger.error("조건검색 해제 실패 (seq=%s): %s", seq, e)


def scan_and_enrich(seq: str) -> list[dict]:
    """
    조건검색 실행 → screener 후처리용 dict 형태로 변환 + 뉴스 이슈 체크.
    반환: [{"stock_code": "005930", "name": "삼성전자", "theme": "조건검색(0)", ...}, ...]
    """
    raw = scan_condition(seq)
    results = []
    for item in raw:
        code = item["code"]
        enriched = {
            "stock_code": code,
            "name": item.get("name", ""),
            "theme": f"조건검색({seq})",
            "stock_diff": 0,
            "theme_diff": 0,
        }
        # 뉴스 이슈 체크 (리스크 필터링용)
        try:
            from news.digest import lookup_stock
            news_info = lookup_stock(item.get("name", ""))
            if news_info:
                issues = news_info.get("issues", [])
                enriched["news_issues"] = issues
                risks = [i for i in issues if any(rk in i for rk in _RISK_KEYWORDS)]
                if risks:
                    enriched["risk_warnings"] = [f"뉴스 리스크: {', '.join(risks)}"]
        except Exception:
            pass
        results.append(enriched)
    return results
