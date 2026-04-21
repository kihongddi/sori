# news/digest.py
# 뉴스 다이제스트 — 하루 1회 AI 요약으로 "종목별 이슈/키워드 맵" 생성
#
# 흐름:
#   1. 채널리더가 하루종일 뉴스 수집 → news_db 저장
#   2. 14:50 build_daily_digest() 호출 → AI가 뉴스를 종목별로 분류
#   3. 15:00 스크리너에서 get_digest() 조회 → 리스크 키워드 종목 필터링/경고
#
# 토큰: 하루 1회 호출 (뉴스 100건 기준 ~2000 토큰)

import json
import logging
from datetime import date

logger = logging.getLogger("sori.news.digest")

# 메모리 캐시 — 당일 다이제스트
_digest_cache: dict = {}  # {"YYYYMMDD": {"종목명": {"sentiment": "호재/악재/중립", "reason": "..."}}}
_digest_date: str = ""


def build_daily_digest() -> dict:
    """
    오늘 수집된 뉴스를 AI에게 한 번에 보내서 종목별 호재/악재 분류.

    반환:
      {
        "삼성전자": {"sentiment": "호재", "reason": "반도체 수주 3조 확정"},
        "한화오션": {"sentiment": "악재", "reason": "대규모 유상증자 발표"},
        ...
      }
    """
    global _digest_cache, _digest_date

    from news.news_db import get_today_news
    from news.summarizer import call_ai

    today_str = date.today().isoformat()
    news_items = get_today_news(limit=100)

    if not news_items:
        logger.info("오늘 수집된 뉴스 없음 — 다이제스트 스킵")
        _digest_cache = {}
        _digest_date = today_str
        return {}

    # 뉴스를 하나의 텍스트로 합침
    news_text = "\n".join(
        f"{i+1}. [{n.get('source','')}] {n['title']}"
        + (f" — {n['body'][:80]}" if n.get("body") else "")
        for i, n in enumerate(news_items)
    )

    prompt = f"""아래는 오늘 수집된 주식/경제 뉴스 {len(news_items)}건이다.

각 뉴스에서 언급된 **개별 종목**(회사명)을 추출하고, 그 종목에 대해 호재/악재/중립을 판단해라.

반환 형식 (JSON만, 다른 텍스트 금지):
{{
  "종목명": {{"sentiment": "호재|악재|중립", "reason": "한 줄 사유"}},
  ...
}}

규칙:
- 개별 종목(회사)만 추출. "코스피", "나스닥" 같은 시장 전체는 제외
- 같은 종목이 여러 뉴스에 나오면 종합 판단
- 뉴스에 종목이 하나도 없으면 빈 객체 {{}} 반환
- JSON만 출력. 설명 텍스트 금지

뉴스 목록:
{news_text}"""

    result = call_ai(
        "너는 주식 뉴스를 종목별로 분류하는 AI야. JSON만 반환해.",
        prompt,
        max_tokens=1500,
    )

    if not result:
        logger.warning("다이제스트 AI 응답 없음")
        _digest_cache = {}
        _digest_date = today_str
        return {}

    # JSON 파싱
    try:
        # AI가 ```json ... ``` 감싸는 경우 처리
        cleaned = result.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned[3:]
            cleaned = cleaned.rsplit("```", 1)[0]
        digest = json.loads(cleaned)
    except json.JSONDecodeError:
        logger.warning("다이제스트 JSON 파싱 실패: %s", result[:200])
        digest = {}

    _digest_cache = digest
    _digest_date = today_str

    logger.info("뉴스 다이제스트 생성: %d종목 분류 (뉴스 %d건 기반)", len(digest), len(news_items))
    for name, info in digest.items():
        issues = info.get("issues", [])
        summary = info.get("summary", "")
        logger.info("  %s: %s | 이슈: %s", name, summary, ", ".join(issues) if issues else "-")

    return digest


def get_digest() -> dict:
    """
    현재 다이제스트 반환. 스크리너에서 호출.
    당일 다이제스트가 없으면 빈 dict.
    """
    global _digest_cache, _digest_date
    if _digest_date != date.today().isoformat():
        return {}  # 어제 캐시 → 무효
    return _digest_cache


def lookup_stock(stock_name: str) -> dict | None:
    """
    특정 종목의 다이제스트 조회.
    반환: {"issues": ["키워드1", ...], "summary": "..."} 또는 None

    종목명이 정확히 매칭 안 되면 부분 매칭 시도.
    """
    digest = get_digest()
    if not digest:
        return None

    # 정확 매칭
    if stock_name in digest:
        return digest[stock_name]

    # 부분 매칭 (다이제스트 키에 종목명 포함 or 반대)
    for key, val in digest.items():
        if stock_name in key or key in stock_name:
            return val

    return None


def get_digest_summary() -> str:
    """텔레그램 전송용 다이제스트 요약 텍스트."""
    digest = get_digest()
    if not digest:
        return "뉴스 다이제스트: 데이터 없음"

    lines = ["📰 <b>오늘 뉴스 다이제스트</b>\n"]
    for name, info in digest.items():
        issues = info.get("issues", [])
        summary = info.get("summary", "")
        issues_str = ", ".join(issues) if issues else "특이사항 없음"
        lines.append(f"  <b>{name}</b>: {summary}")
        if issues:
            lines.append(f"     이슈: {issues_str}")

    return "\n".join(lines)
