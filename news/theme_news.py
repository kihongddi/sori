# news/theme_news.py
# 테마별 뉴스 실시간 수집 → news_db 저장
#
# 흐름:
#   15:00 추천 전 → 오늘 상승 테마 목록 → 테마명으로 네이버 뉴스 검색
#   → news_db 저장 → search_news()가 해당 뉴스 반환 → AI 분석 반영
#
# 주의: 네이버 뉴스 검색은 인증 불필요 (공개 검색)

import html
import logging
import requests
import re
from bs4 import BeautifulSoup
from urllib.parse import quote

logger = logging.getLogger("sori.news.theme_news")

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://search.naver.com",
}


def _normalize_query_variants(query: str) -> list[str]:
    """
    네이버 뉴스 검색용 대체 쿼리 생성.
    예) "조선_Eco선" -> ["조선_Eco선", "조선 Eco선", "조선"]
    """
    q = (query or "").strip()
    if not q:
        return []

    variants: list[str] = [q]

    # 1) 구분자 정리
    cleaned = q.replace("_", " ").replace("/", " ").replace("(", " ").replace(")", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if cleaned and cleaned not in variants:
        variants.append(cleaned)

    # 2) 첫 키워드(테마 핵심) 시도
    base = cleaned.split(" ")[0] if cleaned else q.split("_")[0]
    if base and base not in variants:
        variants.append(base)

    return variants


def _search_naver_news_once(query: str, limit: int = 8) -> list[dict]:
    """
    네이버 뉴스 단일 쿼리 검색 (최신순).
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

        # 2026-04: 뉴스 카드 구조가 간헐적으로 바뀌므로 다중 셀렉터로 대응
        news_areas = soup.select("div.news_area, ul.list_news li.bx, div.group_news ul li.bx")
        if not news_areas:
            return []

        for item in news_areas[:limit]:
            title_tag = item.select_one("a.news_tit")
            desc_tag  = item.select_one("div.dsc_wrap")
            if not title_tag:
                continue
            title = title_tag.get_text(strip=True)
            body  = desc_tag.get_text(strip=True) if desc_tag else ""
            href  = title_tag.get("href", "")
            if title:
                items.append({"title": title, "body": body, "url": href})

        logger.debug("네이버 뉴스 검색 성공 (%s): %d건", query, len(items))
        return items
    except Exception as e:
        logger.warning("네이버 뉴스 검색 오류 (%s): %s", query, e)
        try:
            import traceback
            from telegram_bot.sender import send_error_alert
            send_error_alert(f"네이버 뉴스 검색 실패 ({query})", e, traceback.format_exc())
        except Exception:
            pass
        return []


def _search_naver_news(query: str, limit: int = 8) -> list[dict]:
    """
    네이버 뉴스 검색 (최신순).
    쿼리 변형을 순차 시도해 0건 문제를 완화한다.
    """
    tried: list[str] = []
    for q in _normalize_query_variants(query):
        tried.append(q)
        items = _search_naver_news_once(q, limit=limit)
        if items:
            if q != query:
                logger.info("네이버 뉴스 대체쿼리 성공: '%s' -> '%s' (%d건)", query, q, len(items))
            return items

    logger.warning("네이버 뉴스 검색 결과 없음 (%s) — 시도: %s", query, ", ".join(tried))
    try:
        from telegram_bot.sender import send_status_alert
        send_status_alert(
            f"naver_news_empty:{query}",
            f"📭 <b>[뉴스 검색 0건]</b> 네이버 검색: <code>{html.escape(query)}</code>\n"
            f"시도 쿼리: {html.escape(', '.join(tried))}\n"
            f"검색어/HTML 구조 변경 가능성."
        )
    except Exception:
        pass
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

    if saved == 0 and articles:
        # 네이버는 찾았는데 save_news에서 중복/실패로 0건
        try:
            from telegram_bot.sender import send_status_alert
            send_status_alert(
                f"theme_news_zero:{theme_name}",
                f"⚠️ <b>[테마 뉴스 0건 저장]</b> {theme_name}\n"
                f"네이버에서 {len(articles)}건 검색했으나 모두 중복/실패."
            )
        except Exception:
            pass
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
