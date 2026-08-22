# stock/volume_screener.py
# 거래량 급증 실시간 랭킹 스캐너
#
# 흐름:
#   1. ka10023 (거래량급증) → 상위 30개 종목
#   2. ka10024 (거래량갱신) → 추가 종목
#   3. 뉴스 필터 → "뉴스 없는데 거래량 폭발" 종목만
#   4. 호가잔량 필터 → 매수잔량 > 매도잔량 2배
#   5. 텔레그램 속보

import logging
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.volume_screener")
_KIWOOM_SKIP_LOGGED: set[str] = set()


def _kiwoom_ready(feature: str) -> bool:
    if kw.is_configured():
        return True
    if feature not in _KIWOOM_SKIP_LOGGED:
        logger.info("키움 API 미설정 — %s 스킵", feature)
        _KIWOOM_SKIP_LOGGED.add(feature)
    return False


def scan_volume_surge(market: str = "000", sort_tp: str = "1", qty_tp: str = "5",
                      tm_tp: str = "2", stex: str = "3", top_n: int = 30) -> list[dict]:
    """
    ka10023 — 거래량급증요청.
    반환: [{code, name, price, change_pct, prev_volume, now_volume, surge_qty, surge_ratio}, ...]
    """
    if not _kiwoom_ready("거래량 급증 조회"):
        return []

    try:
        items = kw._call_all(
            "ka10023", "/api/dostk/rkinfo",
            {
                "mrkt_tp": market,
                "sort_tp": sort_tp,
                "tm_tp": tm_tp,
                "trde_qty_tp": qty_tp,
                "tm": "",
                "stk_cnd": "0",
                "pric_tp": "0",
                "stex_tp": stex,
            },
            list_key="trde_qty_sdnin",
        )
    except Exception as e:
        logger.error("거래량급증 조회 실패: %s", e)
        return []

    results = []
    for item in items[:top_n]:
        code = item.get("stk_cd", "").strip()
        if code:
            results.append({
                "code": code,
                "name": item.get("stk_nm", "").strip(),
                "price": kw._parse_price(item.get("cur_prc")),
                "change_pct": kw._parse_float(item.get("flu_rt")),
                "prev_volume": kw._parse_int(item.get("prev_trde_qty")),
                "now_volume": kw._parse_int(item.get("now_trde_qty")),
                "surge_qty": kw._parse_int(item.get("sdnin_qty")),
                "surge_ratio": kw._parse_float(item.get("sdnin_rt")),
            })
    return results


def scan_volume_record(market: str = "000", cycle: str = "5", qty_tp: str = "5",
                       stex: str = "3", top_n: int = 30) -> list[dict]:
    """
    ka10024 — 거래량갱신요청 (신고가/신저가 갱신).
    반환: [{code, name, price, change_pct, prev_volume, now_volume, sell_bid, buy_bid}, ...]
    """
    if not _kiwoom_ready("거래량 갱신 조회"):
        return []

    try:
        items = kw._call_all(
            "ka10024", "/api/dostk/stkinfo",
            {
                "mrkt_tp": market,
                "cycle_tp": cycle,
                "trde_qty_tp": qty_tp,
                "stex_tp": stex,
            },
            list_key="trde_qty_updt",
        )
    except Exception as e:
        logger.error("거래량갱신 조회 실패: %s", e)
        return []

    results = []
    for item in items[:top_n]:
        code = item.get("stk_cd", "").strip()
        if code:
            results.append({
                "code": code,
                "name": item.get("stk_nm", "").strip(),
                "price": kw._parse_price(item.get("cur_prc")),
                "change_pct": kw._parse_float(item.get("flu_rt")),
                "prev_volume": kw._parse_int(item.get("prev_trde_qty")),
                "now_volume": kw._parse_int(item.get("now_trde_qty")),
                "sell_bid": kw._parse_price(item.get("sel_bid")),
                "buy_bid": kw._parse_price(item.get("buy_bid")),
            })
    return results


def filter_no_news(candidates: list[dict], hours: int = 1) -> list[dict]:
    """뉴스 없는 종목만 필터링."""
    from news.news_db import search_company_news
    results = []
    for c in candidates:
        try:
            news = search_company_news(c.get("code", ""), c["name"], limit=3)
            if not news:
                c["news_flag"] = "none"
                results.append(c)
            else:
                c["news_flag"] = "exist"
        except Exception:
            results.append(c)
    return results


def filter_strong_buy_ratio(candidates: list[dict], min_ratio: float = 65.0) -> list[dict]:
    """매수호가잔량 우위 필터링 (ka10004 호가잔량 조회)."""
    if not _kiwoom_ready("호가잔량 조회"):
        return []

    results = []
    for c in candidates:
        try:
            ob = kw.get_orderbook(c["code"])
            ratio = ob.get("buy_ratio", 50.0)
            if ratio >= min_ratio:
                c["buy_ratio"] = ratio
                results.append(c)
        except Exception:
            pass
    return results


def scan_and_report(top_n: int = 10) -> str:
    """
    거래량 급증 스캔 → 필터링 → 텔레그램용 보고서 생성.
    """
    try:
        raw = scan_volume_surge(top_n=30)
    except Exception as e:
        return f"❌ 거래량 급증 조회 실패: {e}"

    if not raw:
        return "📭 거래량 급증 종목 없음 (실제 데이터 없음)"

    # 뉴스 無 필터
    no_news = filter_no_news(raw)
    # 호가잔량 우위 필터
    strong_buy = filter_strong_buy_ratio(no_news)

    lines = [f"📊 <b>거래량 급증 속보</b> (스캔 {len(raw)}건 → 필터 후 {len(strong_buy)}건)\n"]
    for i, r in enumerate(strong_buy[:top_n], 1):
        news_tag = " 🚫뉴스無" if r.get("news_flag") == "none" else ""
        lines.append(
            f"{i}. <b>{r['name']}</b>({r['code']}) | 현재가 {r['price']:,}원 ({r['change_pct']:+.1f}%)\n"
            f"   거래량: {r['now_volume']:,} (전일 {r['prev_volume']:,}) | 급증율 {r['surge_ratio']:.0f}%{news_tag}\n"
            f"   매수잔량비: {r.get('buy_ratio', 50):.0f}%"
        )

    return "\n".join(lines)
