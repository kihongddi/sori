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
import re
from datetime import date

logger = logging.getLogger("sori.news.digest")

# 메모리 캐시 — 당일 다이제스트
_digest_cache: dict = {}  # {"YYYYMMDD": {"종목명": {"issues": [...], "summary": "...", "sentiment": "...", "reason": "..."}}}
_digest_date: str = ""
_digest_metrics: dict = {
    "date": "",
    "input_news_count": 0,
    "digest_stock_count": 0,
    "schema_mismatch_count": 0,
    "issues_nonempty_ratio": 0.0,
    "updated_at": "",
}


def _coerce_issues(raw) -> list[str]:
    """AI 응답의 issues 값을 문자열 리스트로 정규화."""
    if isinstance(raw, list):
        out: list[str] = []
        seen: set[str] = set()
        for item in raw:
            text = str(item or "").strip()
            if not text or text in seen:
                continue
            seen.add(text)
            out.append(text)
        return out
    if isinstance(raw, str):
        text = raw.strip()
        return [text] if text else []
    return []


def _normalize_digest_entry(info: dict) -> dict:
    """
    digest 단일 항목을 스크리너 계약 형식으로 정규화.
    표준키(issues/summary) + 확장키(sentiment/reason)를 함께 유지한다.
    """
    sentiment = str(info.get("sentiment") or "").strip()
    reason = str(info.get("reason") or "").strip()
    summary = str(info.get("summary") or reason or "").strip()
    issues = _coerce_issues(info.get("issues"))

    # 하위호환: 구형 포맷(sentiment/reason)만 와도 issues를 만들어 스코어링 입력을 확보한다.
    if not issues:
        if reason:
            issues = [reason]
        elif sentiment:
            issues = [f"감성:{sentiment}"]

    return {
        "issues": issues,
        "summary": summary,
        "sentiment": sentiment,
        "reason": reason,
    }


def _parse_digest_json(raw: str) -> dict:
    """AI가 JSON 앞뒤에 설명을 붙이거나 코드펜스를 섞어도 객체만 최대한 복구한다."""
    cleaned = str(raw or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned[3:]
        cleaned = cleaned.rsplit("```", 1)[0].strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{.*\}", cleaned, flags=re.S)
    if not match:
        return {}
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def build_daily_digest() -> dict:
    """
    오늘 수집된 뉴스를 AI에게 한 번에 보내서 종목별 호재/악재 분류.

    반환(정규화 후):
      {
        "삼성전자": {
          "issues": ["반도체 수주 3조 확정"],
          "summary": "반도체 수주 3조 확정",
          "sentiment": "호재",
          "reason": "반도체 수주 3조 확정"
        },
        ...
      }
    """
    global _digest_cache, _digest_date, _digest_metrics

    from news.news_db import get_today_news
    from news.summarizer import call_ai

    today_str = date.today().isoformat()
    news_items = get_today_news(limit=100)

    if not news_items:
        logger.info("오늘 수집된 뉴스 없음 — 다이제스트 스킵")
        _digest_cache = {}
        _digest_date = today_str
        _digest_metrics = {
            "date": today_str,
            "input_news_count": 0,
            "digest_stock_count": 0,
            "schema_mismatch_count": 0,
            "issues_nonempty_ratio": 0.0,
            "updated_at": "",
        }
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
  "종목명": {{
    "issues": ["핵심 이슈 1", "핵심 이슈 2"],
    "summary": "한 줄 요약",
    "sentiment": "호재|악재|중립",
    "reason": "판단 근거 한 줄"
  }},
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
        _digest_metrics = {
            "date": today_str,
            "input_news_count": len(news_items),
            "digest_stock_count": 0,
            "schema_mismatch_count": 0,
            "issues_nonempty_ratio": 0.0,
            "updated_at": "",
        }
        return {}

    digest = _parse_digest_json(result)
    if not digest:
        logger.warning("다이제스트 JSON 파싱 실패: %s", result[:200])

    normalized: dict = {}
    schema_mismatch_count = 0
    if isinstance(digest, dict):
        for name, info in digest.items():
            stock_name = str(name or "").strip()
            if not stock_name:
                continue
            if not isinstance(info, dict):
                info = {"summary": str(info or "")}
            if "issues" not in info and ("sentiment" in info or "reason" in info):
                schema_mismatch_count += 1
            normalized[stock_name] = _normalize_digest_entry(info)

    _digest_cache = normalized
    _digest_date = today_str
    digest_stock_count = len(_digest_cache)
    issues_nonempty_count = sum(1 for v in _digest_cache.values() if v.get("issues"))
    _digest_metrics = {
        "date": today_str,
        "input_news_count": len(news_items),
        "digest_stock_count": digest_stock_count,
        "schema_mismatch_count": schema_mismatch_count,
        "issues_nonempty_ratio": round(
            (issues_nonempty_count / digest_stock_count) if digest_stock_count else 0.0, 4
        ),
        "updated_at": date.today().isoformat(),
    }

    logger.info("뉴스 다이제스트 생성: %d종목 분류 (뉴스 %d건 기반)", len(_digest_cache), len(news_items))
    logger.info(
        "digest 품질: schema_mismatch=%d, issues_nonempty_ratio=%.2f",
        _digest_metrics.get("schema_mismatch_count", 0),
        float(_digest_metrics.get("issues_nonempty_ratio", 0.0)),
    )
    for name, info in _digest_cache.items():
        issues = info.get("issues", [])
        summary = info.get("summary", "")
        logger.info("  %s: %s | 이슈: %s", name, summary, ", ".join(issues) if issues else "-")

    return _digest_cache


def get_digest_metrics() -> dict:
    """운영 가드레일용 digest 품질 메트릭 반환."""
    if _digest_date != date.today().isoformat():
        return {
            "date": date.today().isoformat(),
            "input_news_count": 0,
            "digest_stock_count": 0,
            "schema_mismatch_count": 0,
            "issues_nonempty_ratio": 0.0,
            "updated_at": "",
        }
    return dict(_digest_metrics)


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
