# stock/theme_mapper.py
# 테마+종목 매핑 자동화
#
# 흐름:
#   1. ka90001 → 테마 그룹 검색/목록
#   2. ka90002 → 특정 테마 구성 종목 조회
#   3. 선두주 vs 2차 수혜주 분류 (catch-up gap 분석)

import logging
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.theme_mapper")


def search_themes(keyword: str = "", date_tp: str = "10", sort_by: str = "1") -> list[dict]:
    """
    ka90001 — 테마그룹별요청.
    반환: [{code, name, stock_count, change_pct, profit_rate, main_stock}, ...]
    """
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


def get_theme_stocks(theme_code: str, date_tp: str = "2") -> list[dict]:
    """
    ka90002 — 테마구성종목요청.
    반환: [{code, name, price, change_pct, period_return, volume, sell_bid, buy_bid, sell_qty, buy_qty}, ...]
    """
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
