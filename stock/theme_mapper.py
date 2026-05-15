# stock/theme_mapper.py
# 테마+종목 매핑 자동화
#
# 흐름:
#   1. ka90001 → 테마 그룹 검색/목록
#   2. ka90002 → 특정 테마 구성 종목 조회
#   3. 선두주 vs 2차 수혜주 분류 (catch-up gap 분석)

import logging
import time as _time
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.theme_mapper")

_theme_cache: list[dict] = []
_theme_cache_ts: float = 0.0
_KIWOOM_SKIP_LOGGED: set[str] = set()


def _kiwoom_ready(feature: str) -> bool:
    if kw.is_configured():
        return True
    if feature not in _KIWOOM_SKIP_LOGGED:
        logger.info("키움 API 미설정 — %s 스킵", feature)
        _KIWOOM_SKIP_LOGGED.add(feature)
    return False


def search_themes(keyword: str = "", date_tp: str = "1", sort_by: str = "3") -> list[dict]:
    """
    ka90001 — 테마그룹별요청.
    - date_tp: n일전 (1=전일 대비 당일 등락에 가까운 최신 구간). "10"은 10일 전이라 15시 추천에 부적합.
    - sort_by: flu_pl_amt_tp — 3=상위등락률(당일 테마 강도), 1=상위기간수익률.
    반환: [{code, name, stock_count, change_pct, profit_rate, main_stock}, ...]
    """
    if not _kiwoom_ready("테마 검색"):
        return []

    try:
        items = kw._call_all(
            "ka90001", "/api/dostk/thme",
            {
                "qry_tp": "1" if keyword else "0",
                "stk_cd": "",
                "date_tp": date_tp,
                "thema_nm": keyword,
                "flu_pl_amt_tp": sort_by,
                "stex_tp": "3",
            },
            list_key="thema_grp",
        )
    except Exception as e:
        logger.error("테마 검색 실패: %s", e)
        return []

    results = []
    for item in items:
        results.append({
            "code": item.get("thema_grp_cd", "").strip(),
            "name": item.get("thema_nm", "").strip(),
            "stock_count": kw._parse_int(item.get("stk_num")),
            "change_pct": kw._parse_float(item.get("flu_rt")),
            "rising_count": kw._parse_int(item.get("rising_stk_num")),
            "falling_count": kw._parse_int(item.get("fall_stk_num")),
            "profit_rate": kw._parse_float(item.get("dt_prft_rt")),
            "main_stock": item.get("main_stk", "").strip(),
        })
    return results


def get_realtime_rising_themes(limit: int = 5, cache_ttl_sec: int = 45, force_refresh: bool = False) -> list[dict]:
    """
    키움 ka90001 기준 급상승 테마 조회.
    - force_refresh=True: 캐시 무시하고 즉시 새 조회
    - force_refresh=False: cache_ttl_sec 이내면 캐시 재사용 (폴링 부하 완화)
    """
    global _theme_cache, _theme_cache_ts

    now = _time.time()
    if (not force_refresh) and _theme_cache and (now - _theme_cache_ts) < cache_ttl_sec:
        themes = _theme_cache
    else:
        themes = search_themes(sort_by="3", date_tp="1")
        _theme_cache = themes
        _theme_cache_ts = now

    if not themes:
        return []

    ranked = sorted(themes, key=lambda x: x.get("change_pct", 0), reverse=True)
    return ranked[:limit]


def get_theme_cache_age_sec() -> int:
    """현재 테마 캐시 경과 시간(초). 캐시가 없으면 -1."""
    if _theme_cache_ts <= 0:
        return -1
    return int(max(0, _time.time() - _theme_cache_ts))


def get_theme_stocks(theme_code: str, date_tp: str = "1") -> list[dict]:
    """
    ka90002 — 테마구성종목요청.
    반환: [{code, name, price, change_pct, period_return, volume, sell_bid, buy_bid, sell_qty, buy_qty}, ...]
    """
    if not _kiwoom_ready("테마 구성종목 조회"):
        return []

    try:
        body = kw._call(
            "ka90002", "/api/dostk/thme",
            {"date_tp": date_tp, "thema_grp_cd": theme_code, "stex_tp": "3"},
        )
    except Exception as e:
        logger.error("테마 종목 조회 실패 (%s): %s", theme_code, e)
        return []

    items = body.get("thema_comp_stk", [])
    results = []
    for item in items:
        code = item.get("stk_cd", "").strip()
        if code:
            results.append({
                "code": code,
                "name": item.get("stk_nm", "").strip(),
                "price": kw._parse_price(item.get("cur_prc")),
                "change_pct": kw._parse_float(item.get("flu_rt")),
                "period_return": kw._parse_float(item.get("dt_prft_rt_n")),
                "volume": kw._parse_int(item.get("acc_trde_qty")),
                "sell_bid": kw._parse_price(item.get("sel_bid")),
                "sell_qty": kw._parse_int(item.get("sel_req")),
                "buy_bid": kw._parse_price(item.get("buy_bid")),
                "buy_qty": kw._parse_int(item.get("buy_req")),
            })
    return results


def find_catch_up_stocks(theme_code: str, threshold_gap: float = 10.0) -> dict:
    """
    테마 내 선두주 vs 2차 수혜주 분류.
    반환: {"leader": {...}, "catch_up": [...]}
    """
    stocks = get_theme_stocks(theme_code)
    if not stocks:
        return {"leader": None, "catch_up": []}

    # 기간수익률 기준 정렬
    stocks.sort(key=lambda x: x.get("period_return", 0), reverse=True)

    leader = stocks[0] if stocks else None
    if not leader:
        return {"leader": None, "catch_up": []}

    leader_return = leader.get("period_return", 0)
    catch_up = []
    for s in stocks[1:]:
        gap = leader_return - s.get("period_return", 0)
        if gap >= threshold_gap and s.get("change_pct", 0) < 5:
            s["catch_up_gap"] = round(gap, 1)
            catch_up.append(s)

    return {"leader": leader, "catch_up": catch_up}


def _rising_themes_naver(min_diff: float, limit: int) -> list[dict]:
    """키움 테마 API 실패·0건 시 네이버 금융 테마 목록 폴백."""
    try:
        from archive.stock.theme_scanner_naver import get_rising_themes as naver_rising
    except Exception as e:
        logger.warning("네이버 테마 폴백 import 실패: %s", e)
        return []
    try:
        raw = naver_rising(min_diff=min_diff, limit=limit)
        for t in raw:
            t["_source"] = "naver"
        if raw:
            logger.info("네이버 테마 폴백: %d개 (min_diff>=%g)", len(raw), min_diff)
        return raw
    except Exception as e:
        logger.warning("네이버 테마 폴백 조회 실패: %s", e)
        return []


def get_rising_themes(min_diff: float = 3.0, limit: int = 10) -> list[dict]:
    """
    당일 상승 테마만 필터링 (min_diff% 이상).
    오버나이트 스윙 전략용.
    반환: [{"keyword_idx", "keyword", "diff", "score", "rank", "is_hot", "is_new"}, ...]
    """
    themes = search_themes(sort_by="3", date_tp="1")
    if not themes:
        logger.warning("키움 테마 목록(ka90001) 0건 — 네이버 폴백 시도")
        return _rising_themes_naver(min_diff, limit)

    max_pct = max((t.get("change_pct", 0) for t in themes), default=0.0)
    logger.info("키움 테마 %d건 조회, 최고 등락률 %.2f%% (임계 %.1f%%)", len(themes), max_pct, min_diff)

    def _pack(ranked: list[dict]) -> list[dict]:
        out: list[dict] = []
        for rank, t in enumerate(ranked[:limit], 1):
            diff = float(t.get("change_pct", 0))
            out.append({
                "keyword_idx": t.get("code", ""),
                "keyword": t.get("name", ""),
                "diff": diff,
                "score": t.get("profit_rate", 0),
                "rank": rank,
                "is_hot": diff >= 5.0,
                "is_new": False,
                "_source": "kiwoom",
            })
        return out

    rising = [t for t in themes if t.get("change_pct", 0) >= min_diff]
    rising.sort(key=lambda x: x.get("change_pct", 0), reverse=True)
    if rising:
        return _pack(rising)

    # 당일 장세가 약할 때: 임계 완화 후에도 없으면 등락률 상위 테마를 사용(추천 완전 중단 방지)
    for relaxed in (2.0, 1.0, 0.5):
        if relaxed >= min_diff:
            continue
        relaxed_list = [t for t in themes if t.get("change_pct", 0) >= relaxed]
        relaxed_list.sort(key=lambda x: x.get("change_pct", 0), reverse=True)
        if relaxed_list:
            logger.warning(
                "상승 테마 %.1f%% 이상 없음 — 임계 %.1f%% 로 완화 (%d건)",
                min_diff,
                relaxed,
                len(relaxed_list),
            )
            return _pack(relaxed_list[:limit])

    top = sorted(themes, key=lambda x: x.get("change_pct", 0), reverse=True)[:limit]
    if top and top[0].get("change_pct", 0) > 0:
        logger.warning(
            "상승 테마 임계 미달 — 등락률 상위 %d개 테마 사용 (1위 %.2f%%)",
            len(top),
            top[0].get("change_pct", 0),
        )
        return _pack(top)

    naver = _rising_themes_naver(min_diff, limit)
    if naver:
        return naver

    logger.warning("오늘 상승 테마(%g%% 이상) 없음 (키움 최고 %.2f%%)", min_diff, max_pct)
    return []


def _theme_stocks_naver(keyword_idx: int) -> list[dict]:
    try:
        from archive.stock.theme_scanner_naver import get_theme_stocks as naver_stocks
    except Exception:
        return []
    try:
        raw = naver_stocks(int(keyword_idx))
        return [
            {
                "code": s.get("stock_code", ""),
                "name": s.get("name", ""),
                "change_pct": s.get("diff", 0),
            }
            for s in raw
        ]
    except Exception as e:
        logger.warning("네이버 테마 종목 폴백 실패 (idx=%s): %s", keyword_idx, e)
        return []


def get_top_theme_stocks(
    top_themes: int = 5,
    min_theme_diff: float = 3.0,
    stocks_per_theme: int = 10,
    themes: list[dict] = None,
) -> list[dict]:
    """
    상위 상승 테마의 구성 종목 전체 수집.
    반환: [{"stock_code", "name", "theme", "theme_diff", "theme_score", "theme_rank", "stock_diff"}, ...]
    """
    if themes is None:
        themes = get_rising_themes(min_diff=min_theme_diff, limit=top_themes)
    if not themes:
        return []

    seen_codes = set()
    result = []
    for theme in themes:
        theme_code = theme.get("keyword_idx", "")
        if theme_code in ("", None):
            continue

        use_naver = theme.get("_source") == "naver" or isinstance(theme_code, int)
        if use_naver:
            stocks = _theme_stocks_naver(int(theme_code))
        else:
            stocks = get_theme_stocks(str(theme_code))

        for s in stocks[:stocks_per_theme]:
            code = s.get("code", "") or s.get("stock_code", "")
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            result.append({
                "stock_code": code,
                "name": s.get("name", ""),
                "theme": theme.get("keyword", ""),
                "theme_diff": theme.get("diff", 0),
                "theme_score": theme.get("score", 0),
                "theme_rank": theme.get("rank", 0),
                "stock_diff": s.get("change_pct", s.get("diff", 0)),
            })

    if not result:
        logger.warning("테마 구성종목 0건 — 네이버로 후보 재수집 시도")
        naver_themes = _rising_themes_naver(min_theme_diff, top_themes)
        if naver_themes:
            return get_top_theme_stocks(
                top_themes=top_themes,
                min_theme_diff=min_theme_diff,
                stocks_per_theme=stocks_per_theme,
                themes=naver_themes,
            )

    logger.info("테마 구성종목 수집 완료: %d개 테마 → %d종목", len(themes), len(result))
    return result
