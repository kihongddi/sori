# stock/etf_nav.py
# ETF/NAV 차익 거래 스캐너
#
# ka40004 ETF종합추이요청 → NAV vs 현재가 괴리율 계산

import logging
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.etf_nav")


def scan_etf_arbitrage(navpre: str = "0", stex: str = "3", min_gap_pct: float = 0.5) -> list[dict]:
    """
    ka40004 — ETF종합추이요청.
    NAV vs 현재가 괴리율이 min_gap_pct 이상인 ETF 목록 반환.
    """
    try:
        items = kw._call_all(
            "ka40004", "/api/dostk/etf",
            {
                "txon_type": "0",
                "navpre": navpre,
                "mngmcomp": "0000",
                "txon_yn": "0",
                "trace_idex": "0",
                "stex_tp": stex,
            },
            list_key="etfall_mrpr",
        )
    except Exception as e:
        logger.error("ETF 스캔 실패: %s", e)
        return []

    results = []
    for item in items:
        code = item.get("stk_cd", "").strip()
        name = item.get("stk_nm", "").strip()
        price = kw._parse_price(item.get("close_pric"))
        nav = kw._parse_price(item.get("nav"))

        if price <= 0 or nav <= 0:
            continue

        gap_pct = (price - nav) / nav * 100

        if abs(gap_pct) >= min_gap_pct:
            results.append({
                "code": code,
                "name": name,
                "price": price,
                "nav": nav,
                "gap_pct": round(gap_pct, 2),
                "direction": "premium" if gap_pct > 0 else "discount",
                "volume": kw._parse_int(item.get("trde_qty")),
                "trace_index": item.get("trace_idex_nm", ""),
                "drng": item.get("drng", ""),
            })

    # 괴리율 절대값 기준 정렬
    results.sort(key=lambda x: abs(x["gap_pct"]), reverse=True)
    return results


def get_etf_report(top_n: int = 10) -> str:
    """ETF 차익 기회 보고서 생성."""
    results = scan_etf_arbitrage(min_gap_pct=0.3)
    if not results:
        return "[없음] ETF 차익 기회 없음 (괴리율 0.3% 이상)"

    lines = [f"📊 <b>ETF NAV 차익 스캔</b> ({len(results)}건)\n"]
    for r in results[:top_n]:
        icon = "🔴" if r["direction"] == "premium" else "🔵"
        dir_text = "프리미엄" if r["direction"] == "premium" else "디스카운트"
        lines.append(
            f"{icon} <b>{r['name']}</b>({r['code']}) | {dir_text}\n"
            f"   현재가: {r['price']:,}원 | NAV: {r['nav']:,}원 | 괴리율: {r['gap_pct']:+.2f}%\n"
            f"   추종지수: {r['trace_index']} | 거래량: {r['volume']:,}"
        )

    lines.append(
        f"\n💡 프리미엄: ETF가 NAV보다 비쌈 → 조정 시 하락 가능\n"
        f"💡 디스카운트: ETF가 NAV보다 쌈 → 조정 시 상승 가능"
    )
    return "\n".join(lines)
