# news/theme_news.py
# 테마별 뉴스 실시간 수집 → news_db 저장
#
# 흐름:
#   15:00 추천 전 → 오늘 상승 테마 목록 → 테마명으로 네이버 뉴스 검색
#   → news_db 저장 → search_news()가 해당 뉴스 반환 → AI 분석 반영
#
# 주의: 네이버 뉴스 검색은 인증 불필요 (공개 검색)

import logging
import requests
from bs4 import BeautifulSoup
from urllib.parse import quote

logger = logging.getLogger("sori.news.theme_news")

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://search.naver.com",
}


def _search_naver_news(query: str, limit: int = 8) -> list[dict]:
    """
    네이버 뉴스 검색 (최신순).
    반환: [{"title": str, "body": str, "url": str}, ...]
    """
    url = (
        f"https://search.naver.com/search.naver"
        f"?where=news&query={quote(query)}&sort=1&pd=1"  # sort=1: 최신순, pd=1: 1일
    )
    try:
        res = requests.get(url, headers=_HEADERS, timeout=8)
        if res.status_code != 200:
            logger.warning("네이버 뉴스 검색 실패 (%s): HTTP %d", query, res.status_code)
            return []

        soup = BeautifulSoup(res.text, "html.parser")
        items = []

        for item in soup.select("div.news_area")[:limit]:
            title_tag = item.select_one("a.news_tit")
            desc_tag  = item.select_one("div.dsc_wrap")
            if not title_tag:
                continue
            title = title_tag.get_text(strip=True)
            body  = desc_tag.get_text(strip=True) if desc_tag else ""
            href  = title_tag.get("href", "")
            if title:
                items.append({"title": title, "body": body, "url": href})

        return items
    except Exception as e:
        logger.warning("네이버 뉴스 검색 오류 (%s): %s", query, e)
        return []


def collect_news_for_theme(theme_name: str, limit: int = 8) -> int:
    """
    테마명으로 네이버 뉴스 검색 → news_db 저장.
    반환: 새로 저장된 뉴스 건수
    """
    if not theme_name or not theme_name.strip():
        return 0

    from news.news_db import save_news

    articles = _search_naver_news(theme_name.strip(), limit=limit)
    saved = 0
    for art in articles:
        if not art.get("title"):
            continue
        rowid = save_news(
            title=art["title"],
            body=art.get("body", ""),
            source=f"네이버뉴스:{theme_name}",
            url=art.get("url", art["title"]),  # url 없으면 title로 중복 방지
            keywords=[theme_name],
        )
        if rowid and rowid > 0:
            saved += 1

    logger.info("테마 '%s' 뉴스 수집: %d건 저장", theme_name, saved)
    return saved


def collect_news_for_stock(stock_name: str, theme_name: str = "", limit: int = 5) -> int:
    """
    종목명 + 테마명으로 뉴스 수집.
    종목 관련 뉴스와 테마 뉴스를 모두 저장해 AI 분석 시 참고.
    반환: 총 저장 건수
    """
    total = 0
    total += collect_news_for_theme(stock_name, limit=limit)
    if theme_name and theme_name != stock_name:
        total += collect_news_for_theme(theme_name, limit=limit)
    return total
