# stock/theme_scanner.py
# 테마 데이터 수집 — 네이버 금융 (핀업 API 2026-04 서비스 종료로 대체)
# 소스: https://finance.naver.com/sise/theme.nhn
#       https://finance.naver.com/sise/sise_group_detail.naver?type=theme&no={no}

import logging
import requests
from bs4 import BeautifulSoup

logger = logging.getLogger("sori.stock.theme_scanner")

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}

_THEME_LIST_URL   = "https://finance.naver.com/sise/theme.nhn"
_THEME_DETAIL_URL = "https://finance.naver.com/sise/sise_group_detail.naver"


def _parse_float(s: str) -> float:
    try:
        return float(s.replace("%", "").replace(",", "").replace("+", "").strip())
    except Exception:
        return 0.0


def get_today_themes(limit: int = 50) -> list[dict]:
    """
    오늘 테마 목록 반환 (네이버 금융).
    반환 필드: no, keyword, diff(전일대비%), rank
    """
    try:
        r = requests.get(_THEME_LIST_URL, headers=_HEADERS, timeout=10)
        r.encoding = "euc-kr"
        if r.status_code != 200:
            logger.warning("네이버 테마 페이지 실패: %d", r.status_code)
            return []

        soup = BeautifulSoup(r.text, "html.parser")
        table = soup.select_one("table.type_1")
        if not table:
            logger.warning("네이버 테마 테이블을 찾을 수 없음")
            return []

        themes = []
        rank = 0
        for row in table.select("tr"):
            cols = row.select("td")
            if not cols:
                continue
            a = cols[0].select_one("a")
            if not a:
                continue

            href = a.get("href", "")
            if "no=" not in href:
                continue

            no = int(href.split("no=")[-1].split("&")[0])
            keyword = a.text.strip()
            diff_str = cols[1].text.strip() if len(cols) > 1 else "0"
            diff = _parse_float(diff_str)

            rank += 1
            themes.append({
                "keyword_idx": no,
                "keyword": keyword,
                "diff": diff,
                "score": abs(diff),
                "rank": rank,
                "is_hot": diff >= 5.0,
                "is_new": False,
            })

            if rank >= limit:
                break

        logger.info("네이버 테마 수집: %d개", len(themes))
        return themes

    except Exception as e:
        logger.error("get_today_themes 오류: %s", e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert("theme_scanner.get_today_themes 실패", e, traceback.format_exc())
        except Exception:
            pass
        return []


def get_rising_themes(min_diff: float = 3.0, limit: int = 10) -> list[dict]:
    """
    당일 상승 테마만 필터링 (min_diff% 이상).
    오버나이트 스윙 전략용.
    """
    themes = get_today_themes(limit=50)
    rising = [t for t in themes if t["diff"] >= min_diff]
    rising.sort(key=lambda x: x["diff"], reverse=True)
    return rising[:limit]


def get_theme_stocks(keyword_idx: int) -> list[dict]:
    """
    테마 구성 종목 반환 (네이버 금융 테마 상세).
    반환 필드: stock_code, name, diff(등락률%)
    """
    try:
        r = requests.get(
            _THEME_DETAIL_URL,
            params={"type": "theme", "no": keyword_idx},
            headers=_HEADERS,
            timeout=10,
        )
        r.encoding = "euc-kr"
        if r.status_code != 200:
            return []

        soup = BeautifulSoup(r.text, "html.parser")
        table = soup.select_one("table.type_5")
        if not table:
            return []

        stocks = []
        for row in table.select("tr"):
            cols = row.select("td")
            if len(cols) < 5:
                continue
            a = cols[0].select_one("a")
            if not a:
                continue

            href = a.get("href", "")
            code = href.split("code=")[-1][:6] if "code=" in href else ""
            if not code or not code.isdigit():
                continue

            name = a.text.replace("*", "").strip()
            # cols: [0]=종목명, [1]=관련정보, [2]=현재가, [3]=전일비, [4]=등락률
            diff_str = cols[4].text.strip() if len(cols) > 4 else "0"
            diff = _parse_float(diff_str)

            stocks.append({
                "stock_code": code,
                "name": name,
                "diff": diff,
            })

        return stocks

    except Exception as e:
        logger.error("get_theme_stocks(%d) 오류: %s", keyword_idx, e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"theme_scanner.get_theme_stocks 실패 (idx={keyword_idx})", e, traceback.format_exc())
        except Exception:
            pass
        return []


def get_top_theme_stocks(
    top_themes: int = 5,
    min_theme_diff: float = 3.0,
    stocks_per_theme: int = 10,
    themes: list[dict] = None,
) -> list[dict]:
    """
    상위 상승 테마의 구성 종목 전체 수집.
    반환: [{"stock_code", "name", "theme", "theme_diff", "stock_diff"}, ...]
    """
    if themes is None:
        themes = get_rising_themes(min_diff=min_theme_diff, limit=top_themes)
    if not themes:
        logger.warning("오늘 상승 테마(%g%% 이상)가 없음", min_theme_diff)
        return []

    seen_codes = set()
    result = []
    for theme in themes:
        stocks = get_theme_stocks(theme["keyword_idx"])
        for s in stocks[:stocks_per_theme]:
            code = s["stock_code"]
            if code in seen_codes:
                continue
            seen_codes.add(code)
            result.append({
                "stock_code": code,
                "name": s["name"],
                "theme": theme["keyword"],
                "theme_diff": theme["diff"],
                "theme_score": theme["score"],
                "theme_rank": theme["rank"],
                "stock_diff": s["diff"],
            })

    logger.info("테마 구성종목 수집 완료: %d개 테마 → %d종목", len(themes), len(result))
    return result


def get_theme_continuity(keyword_idx: int, days: int = 3) -> dict:
    """
    테마 연속성 — 향후 news_db 히스토리 누적 후 확장 예정.
    """
    return {"days_rising": None, "note": "테마 연속성 데이터 누적 중"}
