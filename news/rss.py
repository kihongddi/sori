# rss.py
# RSS로 뉴스를 수집하는 파일
# RSS = 뉴스 사이트가 새 기사를 자동으로 알려주는 규격
#
# MVP: 한국경제 RSS
# 나중에 이데일리, 머니투데이, Reuters 등 추가 예정

import feedparser
import hashlib
from datetime import datetime

# ─────────────────────────────────────────
# RSS 소스 목록
# ─────────────────────────────────────────

RSS_SOURCES = {
    "한국경제": {
        "url": "https://www.hankyung.com/feed/all-news",
        "tier": 1,
        "trust_score": 12,
    },
    # "이데일리": {  # RSS URL 확인 필요
    #     "url": "",
    #     "tier": 1,
    #     "trust_score": 10,
    # },
    # "머니투데이": {  # RSS URL 확인 필요
    #     "url": "",
    #     "tier": 1,
    #     "trust_score": 10,
    # },
    "연합뉴스": {
        "url": "https://www.yna.co.kr/rss/economy.xml",
        "tier": 1,
        "trust_score": 12,
    },
}

# 광고/홍보성 기사 필터링 키워드
AD_KEYWORDS = ["[광고]", "[후원]", "[협찬]", "PR", "sponsored", "promoted"]


def get_rss_news(max_articles: int = 20) -> list:
    """
    등록된 모든 RSS 소스에서 뉴스를 수집하는 함수예요.

    매개변수:
        max_articles (int): 소스당 최대 기사 수 (기본값: 20)

    반환값:
        list: 뉴스 정보 딕셔너리들의 리스트
    """
    all_news = []
    seen_hashes = set()  # 중복 체크용 (이미 본 기사 저장)

    for source_name, source_info in RSS_SOURCES.items():
        print(f"📡 {source_name} RSS 수집 중...")
        articles = _fetch_rss(source_name, source_info, max_articles, seen_hashes)
        all_news.extend(articles)
        print(f"✅ {source_name}: {len(articles)}건 수집")

    print(f"📰 RSS 총 {len(all_news)}건 수집 완료")
    return all_news


def _fetch_rss(source_name: str, source_info: dict, max_articles: int, seen_hashes: set) -> list:
    """
    RSS 소스 하나에서 기사를 가져오는 내부 함수예요.
    """
    result = []

    try:
        # RSS 피드 파싱 (feedparser가 알아서 읽어옴)
        feed = feedparser.parse(source_info["url"])

        # 피드가 정상적으로 로드됐는지 확인
        if feed.bozo:  # bozo = feedparser에서 오류 표시 플래그
            print(f"⚠️ {source_name} RSS 파싱 경고 (계속 진행)")

        for entry in feed.entries[:max_articles]:
            # 기사 제목 가져오기
            title = entry.get("title", "").strip()

            # 제목 없으면 건너뜀
            if not title:
                continue

            # 광고 기사 필터링
            if any(ad_kw in title for ad_kw in AD_KEYWORDS):
                continue

            # 중복 체크: 제목으로 해시(고유 지문) 만들기
            title_hash = hashlib.md5(title.encode("utf-8")).hexdigest()
            if title_hash in seen_hashes:
                continue  # 이미 본 기사면 건너뜀
            seen_hashes.add(title_hash)

            # 발행 시간 파싱
            pub_date = ""
            if hasattr(entry, "published_parsed") and entry.published_parsed:
                try:
                    pub_date = datetime(*entry.published_parsed[:6]).strftime("%Y%m%d %H:%M")
                except Exception:
                    pub_date = ""

            # 기사 URL
            link = entry.get("link", "")

            # 기사 요약/설명
            summary = ""
            if hasattr(entry, "summary"):
                summary = entry.summary[:200]  # 너무 길면 200자까지만

            result.append({
                "source": source_name,                                        # 출처
                "title": title,                                                # 제목
                "summary": summary,                                            # 요약
                "date": pub_date,                                              # 날짜
                "url": link,                                                   # 기사 링크
                "importance": _calc_rss_importance(title, source_info),       # 중요도 점수
                "hash": title_hash                                             # 중복 체크용 해시
            })

    except Exception as e:
        print(f"❌ {source_name} RSS 수집 오류: {e}")

    return result


def _calc_rss_importance(title: str, source_info: dict) -> int:
    """
    RSS 기사 하나의 중요도 점수를 계산하는 내부 함수예요.
    설계 문서 A-3의 점수 체계 (임시 버전).
    """
    score = 0

    # 뉴스 유형 점수: RSS는 일반 기사 (기본 10점, 속보 키워드 있으면 30점)
    breaking_keywords = ["속보", "긴급", "급등", "폭등", "급락", "폭락", "상한가", "하한가"]
    if any(kw in title for kw in breaking_keywords):
        score += 30  # 속보성
    else:
        score += 10  # 일반 기사

    # 시장 영향력: 제목 키워드로 판단
    market_keywords = ["금리", "환율", "코스피", "코스닥", "반도체", "정부", "정책", "법안"]
    sector_keywords = ["배터리", "바이오", "AI", "자동차", "건설", "철강", "화학"]
    stock_keywords = ["수주", "계약", "실적", "흑자", "적자", "배당"]

    if any(kw in title for kw in market_keywords):
        score += 30  # 시장 전체 영향
    elif any(kw in title for kw in sector_keywords):
        score += 20  # 섹터(업종) 영향
    elif any(kw in title for kw in stock_keywords):
        score += 10  # 개별 종목 영향
    else:
        score += 5   # 기타

    # 시의성: 지금 당장 수집된 기사 = 15점
    score += 15

    # 출처 신뢰도
    score += source_info.get("trust_score", 8)

    return score
