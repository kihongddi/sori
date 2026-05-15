# stock/etf_nav.py
# ETF/NAV 차익 거래 스캐너
#
# ka40004 ETF종합추이요청 → NAV vs 현재가 괴리율 계산

import logging
from stock import kiwoom_api as kw

logger = logging.getLogger("sori.stock.etf_nav")

# 국내 대표지수 ETF — LP 방어 의무 1%
_DOMESTIC_BENCHMARKS = ("코스피200", "KOSPI200", "코스닥150", "KOSDAQ150", "KRX300")
_KIWOOM_SKIP_LOGGED: set[str] = set()
# 거래정지·단위 불일치 등으로 비현실적인 괴리가 나올 때 스캔/알림에서 제외
_ETF_NAV_MAX_SANE_GAP_PCT = 80.0
_ETF_NAV_MAX_PRICE_NAV_RATIO = 10.0


def _kiwoom_ready(feature: str) -> bool:
    if kw.is_configured():
        return True
    if feature not in _KIWOOM_SKIP_LOGGED:
        logger.info("키움 API 미설정 — %s 스킵", feature)
        _KIWOOM_SKIP_LOGGED.add(feature)
    return False


def _get_etf_threshold(trace_index: str) -> float:
    """ETF 추종지수에 따라 괴리율 알림 기준 결정."""
    ti = trace_index.upper()
    if any(b in ti for b in _DOMESTIC_BENCHMARKS):
        return 1.0   # 국내 대표지수
    return 2.0       # 테마/섹터/해외


def scan_etf_arbitrage(navpre: str = "0", stex: str = "3", min_gap_pct: float = None) -> list[dict]:
    """
    ka40004 — ETF종합추이요청.
    NAV vs 현재가 괴리율이 기준 이상인 ETF 목록 반환.
    min_gap_pct가 None이면 ETF 유형별 기준(국내 1.0% / 해외·테마 2.0%) 적용.
    """
    if not _kiwoom_ready("ETF NAV 스캔"):
        return []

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
        # nav에는 소수점(예: +74908.10)이 자주 포함되어 _parse_price(int)로는 0으로 떨어질 수 있다.
        # 실시간 괴리율 계산은 float 파싱으로 처리한다.
        price = abs(kw._parse_float(item.get("close_pric")))
        nav = abs(kw._parse_float(item.get("nav")))

        if price <= 0 or nav <= 0:
            continue

        gap_pct = (price - nav) / nav * 100
        threshold = min_gap_pct if min_gap_pct is not None else _get_etf_threshold(item.get("trace_idex_nm", ""))

        ratio = max(price, nav) / min(price, nav)
        if ratio > _ETF_NAV_MAX_PRICE_NAV_RATIO:
            continue
        if abs(gap_pct) > _ETF_NAV_MAX_SANE_GAP_PCT:
            continue

        if abs(gap_pct) >= threshold:
            results.append({
                "code": code,
                "name": name,
                "price": int(round(price)),
                "nav": int(round(nav)),
                "gap_pct": round(gap_pct, 2),
                "threshold": threshold,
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
    results = scan_etf_arbitrage()
    if not results:
        return "📭 ETF 차익 기회 없음 (국내 1.0% / 테마·해외 2.0% 이상)"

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
