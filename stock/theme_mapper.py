# stock/theme_mapper.py
# 테마+종목 매핑 자동화
#
# 흐름:
#   1. ka90001 → 테마 그룹 검색/목록
#   2. ka90002 → 특정 테마 구성 종목 조회
#   3. 선두주 vs 2차 수혜주 분류 (catch-up gap 분석)

import logging
import os
import time as _time
from datetime import datetime
from zoneinfo import ZoneInfo
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.theme_mapper")

_theme_cache: list[dict] = []
_theme_cache_ts: float = 0.0
_KIWOOM_SKIP_LOGGED: set[str] = set()

# 15:00 스크리너 최소 후보 — 이보다 적으면 테마·임계 확장
MIN_THEME_CANDIDATES = int(os.getenv("THEME_MIN_CANDIDATES", "15"))
MAX_THEME_EXPAND = int(os.getenv("THEME_MAX_EXPAND", "15"))
BROAD_SWING_MAX_CANDIDATES = int(os.getenv("BROAD_SWING_MAX_CANDIDATES", "80"))
BROAD_SWING_UNIVERSE_SIZE = int(os.getenv("BROAD_SWING_UNIVERSE_SIZE", "180"))
BROAD_SWING_MAX_SCAN = int(os.getenv("BROAD_SWING_MAX_SCAN", "120"))
BROAD_SWING_MARKET_CANDIDATES = int(os.getenv("BROAD_SWING_MARKET_CANDIDATES", "45"))
_KST = ZoneInfo("Asia/Seoul")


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


def _naver_idx_for_keyword(keyword: str) -> int | None:
    """키움 테마명 → 네이버 테마 no (ka90002 0건 시 폴백)."""
    kw_name = str(keyword or "").strip()
    if not kw_name:
        return None
    try:
        from archive.stock.theme_scanner_naver import get_today_themes
        for t in get_today_themes(limit=80):
            nk = str(t.get("keyword") or "").strip()
            if nk == kw_name or kw_name in nk or nk in kw_name:
                return int(t["keyword_idx"])
    except Exception as e:
        logger.info("네이버 테마명 매칭 실패 (%s): %s", kw_name, e)
    return None


def _fetch_theme_constituents(theme: dict) -> tuple[list[dict], str]:
    """테마 1개 구성종목. 반환: (종목리스트, source_tag)."""
    theme_code = theme.get("keyword_idx", "")
    theme_name = str(theme.get("keyword") or "")
    if theme_code in ("", None):
        return [], "empty_code"

    use_naver = theme.get("_source") == "naver" or isinstance(theme_code, int)
    if use_naver:
        stocks = _theme_stocks_naver(int(theme_code))
        return stocks, "naver" if stocks else "naver_empty"

    stocks = get_theme_stocks(str(theme_code))
    if stocks:
        return stocks, "kiwoom"

    naver_idx = _naver_idx_for_keyword(theme_name)
    if naver_idx is not None:
        stocks = _theme_stocks_naver(naver_idx)
        if stocks:
            logger.info(
                "테마 '%s' ka90002 0건 → 네이버 폴백 %d종목 (no=%s)",
                theme_name,
                len(stocks),
                naver_idx,
            )
            return stocks, "naver_fallback"

    logger.warning("테마 '%s' (code=%s) 구성종목 0건", theme_name, theme_code)
    return [], "kiwoom_empty"


def _append_theme_stocks(
    themes: list[dict],
    *,
    stocks_per_theme: int,
    seen_codes: set[str],
    result: list[dict],
) -> int:
    """themes 순회해 result에 종목 추가. 종목이 1개 이상 추가된 테마 수 반환."""
    themes_with_stocks = 0
    for theme in themes:
        stocks, source = _fetch_theme_constituents(theme)
        added = 0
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
                "candidate_source": "theme",
                "candidate_sources": ["theme"],
                "candidate_source_labels": ["상승테마"],
            })
            added += 1
        if added > 0:
            themes_with_stocks += 1
        logger.info(
            "테마 '%s' code=%s source=%s raw=%d added=%d",
            theme.get("keyword", ""),
            theme.get("keyword_idx", ""),
            source,
            len(stocks),
            added,
        )
    return themes_with_stocks


def get_top_theme_stocks(
    top_themes: int = 5,
    min_theme_diff: float = 3.0,
    stocks_per_theme: int = 10,
    themes: list[dict] = None,
    min_candidates: int | None = None,
) -> list[dict]:
    """
    상위 상승 테마의 구성 종목 전체 수집.
    후보가 min_candidates(기본 MIN_THEME_CANDIDATES) 미만이면 테마·임계를 확장한다.
    반환: [{"stock_code", "name", "theme", "theme_diff", "theme_score", "theme_rank", "stock_diff"}, ...]
    """
    min_candidates = MIN_THEME_CANDIDATES if min_candidates is None else min_candidates

    if themes is None:
        themes = get_rising_themes(min_diff=min_theme_diff, limit=top_themes)
    if not themes:
        return []

    seen_codes: set[str] = set()
    result: list[dict] = []
    tried_theme_ids: set = set()

    def _theme_id(t: dict):
        return t.get("keyword_idx"), t.get("keyword")

    for t in themes:
        tried_theme_ids.add(_theme_id(t))

    _append_theme_stocks(
        themes,
        stocks_per_theme=stocks_per_theme,
        seen_codes=seen_codes,
        result=result,
    )

    if len(result) < min_candidates:
        for expanded_min, expanded_limit in (
            (2.0, min(MAX_THEME_EXPAND, 10)),
            (1.0, MAX_THEME_EXPAND),
            (0.5, MAX_THEME_EXPAND),
        ):
            if len(result) >= min_candidates:
                break
            more = get_rising_themes(min_diff=expanded_min, limit=expanded_limit)
            new_themes = [t for t in more if _theme_id(t) not in tried_theme_ids]
            if not new_themes:
                continue
            for t in new_themes:
                tried_theme_ids.add(_theme_id(t))
            before = len(result)
            _append_theme_stocks(
                new_themes,
                stocks_per_theme=stocks_per_theme,
                seen_codes=seen_codes,
                result=result,
            )
            if len(result) > before:
                logger.info(
                    "후보 확대: min_diff=%.1f limit=%d → +%d종목 (총 %d)",
                    expanded_min,
                    expanded_limit,
                    len(result) - before,
                    len(result),
                )

    if not result:
        logger.warning("테마 구성종목 0건 — 네이버로 후보 재수집 시도")
        naver_themes = _rising_themes_naver(min_theme_diff, top_themes)
        if naver_themes:
            return get_top_theme_stocks(
                top_themes=top_themes,
                min_theme_diff=min_theme_diff,
                stocks_per_theme=stocks_per_theme,
                themes=naver_themes,
                min_candidates=min_candidates,
            )

    unique_themes = len({r.get("theme") for r in result if r.get("theme")})
    logger.info(
        "테마 구성종목 수집 완료: %d개 테마 시도 → %d종목 (고유테마=%d)",
        len(tried_theme_ids),
        len(result),
        unique_themes,
    )
    return result


def _normalise_candidate_code(candidate: dict) -> str:
    code = str(candidate.get("stock_code") or candidate.get("code") or "").strip()
    if "_" in code:
        code = code.split("_")[0]
    return code.zfill(6) if code.isdigit() else code


def _merge_candidate(target: dict, incoming: dict) -> None:
    sources = [str(x) for x in (target.get("candidate_sources") or []) if str(x).strip()]
    labels = [str(x) for x in (target.get("candidate_source_labels") or []) if str(x).strip()]
    details = list(target.get("candidate_source_details") or [])
    for source in incoming.get("candidate_sources") or [incoming.get("candidate_source") or "unknown"]:
        source = str(source or "").strip()
        if source and source not in sources:
            sources.append(source)
    for label in incoming.get("candidate_source_labels") or []:
        label = str(label or "").strip()
        if label and label not in labels:
            labels.append(label)
    details.extend(incoming.get("candidate_source_details") or [])
    target["candidate_sources"] = sources
    target["candidate_source_labels"] = labels
    target["candidate_source"] = sources[0] if sources else target.get("candidate_source")
    if details:
        target["candidate_source_details"] = details
    if not target.get("name") and incoming.get("name"):
        target["name"] = incoming.get("name")


def _dedupe_candidates(candidates: list[dict], *, limit: int) -> list[dict]:
    by_code: dict[str, dict] = {}
    out: list[dict] = []
    for raw in candidates or []:
        item = dict(raw)
        code = _normalise_candidate_code(item)
        if not code:
            continue
        item["stock_code"] = code
        item.setdefault("candidate_source", "unknown")
        item.setdefault("candidate_sources", [item["candidate_source"]])
        item.setdefault("candidate_source_labels", [])
        if code in by_code:
            _merge_candidate(by_code[code], item)
            continue
        by_code[code] = item
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _volume_candidates() -> list[dict]:
    out: list[dict] = []
    try:
        from stock.volume_screener import scan_volume_record, scan_volume_surge
        scans = (
            ("volume_surge", "거래량급증", scan_volume_surge(top_n=30)),
            ("volume_record", "거래량갱신", scan_volume_record(top_n=30)),
        )
    except Exception as e:
        logger.warning("거래량 후보 수집 실패: %s", e)
        return out

    for source, label, rows in scans:
        for row in rows or []:
            code = _normalise_candidate_code(row)
            if not code:
                continue
            change_pct = float(row.get("change_pct") or 0.0)
            out.append(
                {
                    "stock_code": code,
                    "name": row.get("name", ""),
                    "theme": label,
                    "theme_diff": 0.0,
                    "theme_score": 0.0,
                    "theme_rank": 0,
                    "stock_diff": change_pct,
                    "candidate_source": source,
                    "candidate_sources": [source],
                    "candidate_source_labels": [label],
                    "candidate_source_details": [
                        {
                            "source": source,
                            "change_pct": change_pct,
                            "now_volume": row.get("now_volume"),
                            "prev_volume": row.get("prev_volume"),
                            "surge_ratio": row.get("surge_ratio"),
                        }
                    ],
                }
            )
    return out


def _market_broad_candidates_today() -> list[dict]:
    try:
        from stock.data import resolve_code
        from stock.walkforward_daily_swing import build_momentum_candidates_for_date, krx_marcap_universe

        today = datetime.now(tz=_KST).date()
        universe = krx_marcap_universe(BROAD_SWING_UNIVERSE_SIZE)
        rows, diag = build_momentum_candidates_for_date(
            today,
            universe,
            max_scan=BROAD_SWING_MAX_SCAN,
            max_candidates=BROAD_SWING_MARKET_CANDIDATES,
            diagnostics=True,
        )
        for row in rows:
            code = _normalise_candidate_code(row)
            if not code:
                continue
            if not row.get("name") or row.get("name") == code:
                try:
                    _code, name = resolve_code(code)
                    if name:
                        row["name"] = name
                except Exception:
                    pass
        logger.info(
            "시장 확장 후보 수집 완료: %d종목 source=%s",
            len(rows),
            (diag or {}).get("source_counts", {}),
        )
        return rows
    except Exception as e:
        logger.warning("시장 확장 후보 수집 실패: %s", e)
        return []


def get_broad_swing_candidates(
    top_themes: int = 5,
    min_theme_diff: float = 3.0,
    stocks_per_theme: int = 10,
    themes: list[dict] = None,
    *,
    max_candidates: int | None = None,
) -> list[dict]:
    """
    Build the live 15:00 candidate pool.

    It starts with rising-theme constituents, then adds volume-surge,
    high-liquidity, pullback, cooled-off strength, and leader-like market
    candidates. Final recommendation quality is still decided by screener.py.
    """
    max_candidates = BROAD_SWING_MAX_CANDIDATES if max_candidates is None else int(max_candidates)
    if themes is None:
        themes = get_rising_themes(min_diff=min_theme_diff, limit=top_themes)
    theme_candidates = get_top_theme_stocks(
        top_themes=top_themes,
        min_theme_diff=min_theme_diff,
        stocks_per_theme=stocks_per_theme,
        themes=themes,
    ) if themes else []
    volume_candidates = _volume_candidates()
    market_candidates = _market_broad_candidates_today()
    theme_quota = max(20, max_candidates // 2)
    market_quota = max(20, max_candidates // 2)
    volume_quota = max(10, max_candidates // 4)
    combined = []
    combined.extend(theme_candidates[:theme_quota])
    combined.extend(market_candidates[:market_quota])
    combined.extend(volume_candidates[:volume_quota])
    combined.extend(theme_candidates[theme_quota:])
    combined.extend(market_candidates[market_quota:])
    combined.extend(volume_candidates[volume_quota:])
    out = _dedupe_candidates(combined, limit=max_candidates)
    source_counts: dict[str, int] = {}
    for item in out:
        for source in item.get("candidate_sources") or [item.get("candidate_source") or "unknown"]:
            source_counts[str(source)] = source_counts.get(str(source), 0) + 1
    logger.info(
        "15:00 후보 확장 완료: theme=%d total=%d source=%s",
        len(theme_candidates),
        len(out),
        source_counts,
    )
    return out
