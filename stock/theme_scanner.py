# stock/theme_scanner.py
# 핀업(finup.co.kr) 테마 데이터 수집
# API: https://stockdata.finup.co.kr/api
#   - ThemeCaptureChart  : 당일 테마 목록 (등락률, 스코어, 순위)
#   - ThemeRelationStock : 테마 구성 종목 (종목코드, 등락률)

import requests
import logging
from datetime import datetime

logger = logging.getLogger("sori.stock.theme_scanner")

_API_BASE   = "https://stockdata.finup.co.kr/api"
_HEADERS = {
    "User-Agent":   "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Content-Type": "application/json; charset=utf-8",
    "Origin":       "https://finance.finup.co.kr",
    "Referer":      "https://finance.finup.co.kr/Lab/ThemeLog",
}


def get_today_themes(limit: int = 20) -> list[dict]:
    """
    오늘 테마 목록 반환 (핀업 ThemeCaptureChart).
    반환 필드:
      keyword_idx, keyword, diff, score, rank, is_hot, is_new
    """
    try:
        r = requests.post(
            f"{_API_BASE}/ThemeCaptureChart",
            headers=_HEADERS,
            data='{"CaptureIdx":""}',
            timeout=10,
        )
        r.encoding = "utf-8"
        if r.status_code != 200:
            logger.warning("핀업 테마 API 실패: %d", r.status_code)
            return []
        raw = r.json()
        themes = []
        for item in raw[:limit]:
            themes.append({
                "keyword_idx": item.get("KeywordIdx"),
                "keyword":     item.get("Keyword", ""),
                "diff":        round(float(item.get("Diff", 0)), 2),
                "score":       float(item.get("Score", 0)),
                "rank":        int(item.get("Rank", 99)),
                "is_hot":      bool(item.get("Hot", 0)),
                "is_new":      bool(item.get("New", 0)),
            })
        return themes
    except Exception as e:
        logger.error("get_today_themes 오류: %s", e)
        return []


def get_rising_themes(min_diff: float = 3.0, limit: int = 10) -> list[dict]:
    """
    당일 상승 테마만 필터링 (min_diff% 이상 오른 테마).
    오버나이트 스윙 전략용 — 오늘 오른 테마가 내일도 이어질 가능성 높음.
    """
    themes = get_today_themes(limit=50)
    rising = [t for t in themes if t["diff"] >= min_diff]
    rising.sort(key=lambda x: x["diff"], reverse=True)
    return rising[:limit]


def get_theme_stocks(keyword_idx: int) -> list[dict]:
    """
    테마 구성 종목 반환 (ThemeRelationStock).
    반환 필드: stock_code, name, diff
    거래대금/거래량은 Naver API에서 별도 수집 (Finup은 장중만 제공)
    """
    try:
        import json
        r = requests.post(
            f"{_API_BASE}/ThemeRelationStock",
            headers=_HEADERS,
            data=json.dumps({"KeywordIdx": keyword_idx}),
            timeout=10,
        )
        r.encoding = "utf-8"
        if r.status_code != 200:
            return []
        stocks = []
        for item in r.json():
            code = str(item.get("StockCode", "")).zfill(6)
            if not code or code == "000000":
                continue
            stocks.append({
                "stock_code": code,
                "name":       item.get("Keyword", ""),
                "diff":       round(float(item.get("Diff", 0)), 2),
            })
        return stocks
    except Exception as e:
        logger.error("get_theme_stocks(%d) 오류: %s", keyword_idx, e)
        return []


def get_top_theme_stocks(
    top_themes: int = 5,
    min_theme_diff: float = 3.0,
    stocks_per_theme: int = 10,
) -> list[dict]:
    """
    상위 상승 테마의 구성 종목 전체 수집.
    반환: [{"stock_code", "name", "theme", "theme_diff", "stock_diff"}, ...]
    """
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
                "stock_code":  code,
                "name":        s["name"],
                "theme":       theme["keyword"],
                "theme_diff":  theme["diff"],
                "theme_score": theme["score"],
                "theme_rank":  theme["rank"],
                "stock_diff":  s["diff"],
            })

    logger.info("테마 구성종목 수집 완료: %d개 테마 → %d종목", len(themes), len(result))
    return result


def get_theme_continuity(keyword_idx: int, days: int = 3) -> dict:
    """
    테마 연속성 확인 — 며칠째 오르는 테마인지.
    연속 상승 테마 = 더 안전한 오버나이트 (모멘텀 지속 가능성 높음).
    단발 이슈 테마 = 리스크 높음.
    """
    # 현재 핀업 API는 당일 스냅샷만 제공 (과거 히스토리 미지원)
    # → 향후 news_db에 테마 히스토리 누적 후 여기서 조회하도록 확장 예정
    return {"days_rising": None, "note": "테마 연속성 데이터 누적 중"}
