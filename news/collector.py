# collector.py
# 뉴스 수집 전체를 총괄하는 파일
# DART + RSS를 한꺼번에 수집하고, 정렬해서 텔레그램으로 보내요
#
# 사용 예시:
#   from news.collector import run_morning_briefing
#   run_morning_briefing()

from datetime import date
from news.dart import get_recent_disclosures
from news.rss import get_rss_news
from news.summarizer import simplify_batch
from telegram_bot.sender import send_message

_CATEGORIES = [
    ("📊 경제·금융",   ["금리", "환율", "물가", "인플레이션", "기준금리", "국채", "한은", "연준", "Fed", "통화", "외환보유", "경상수지", "GDP", "성장률"]),
    ("🏭 기업·산업",   ["수주", "계약", "실적", "흑자", "적자", "영업이익", "매출", "반도체", "배터리", "바이오", "자동차", "철강", "화학", "조선", "건설"]),
    ("💹 주식·증시",   ["코스피", "코스닥", "주가", "상한가", "하한가", "외국인", "기관", "순매수", "순매도", "IPO", "공모", "증자", "배당"]),
    ("🌍 국제·외교",   ["미국", "중국", "일본", "유럽", "관세", "무역", "제재", "전쟁", "협정", "G7", "OPEC", "원유", "유가"]),
    ("🏛️ 정책·규제",  ["정부", "기획재정부", "금융위", "법안", "규제", "세금", "예산", "지원", "보조금", "정책"]),
]
_OTHER = "📰 기타"


def _categorize(title: str) -> str:
    for cat_name, keywords in _CATEGORIES:
        if any(kw in title for kw in keywords):
            return cat_name
    return _OTHER


def run_morning_briefing():
    """
    아침 브리핑 실행 함수예요.
    DART 공시 + RSS 뉴스를 전부 모아서 중요도 순으로 텔레그램에 보냅니다.

    F-1 (아침 브리핑) 에 해당하는 기능이에요.
    """
    print("\n" + "="*40)
    print("  아침 브리핑 시작")
    print("="*40)

    # ── 1. 뉴스 수집 ──────────────────────
    rss_news = get_rss_news(max_articles=20)

    # ── 2. 텔레그램 메시지 만들기 ──────────
    _send_rss_briefing(rss_news)

    print("✅ 아침 브리핑 전송 완료!")


def _send_dart_briefing(dart_news: list):
    """
    DART 공시 목록을 텔레그램으로 보내는 함수예요.
    """
    if not dart_news:
        send_message("📋 <b>[DART 공시]</b>\n오늘 주요 공시가 없습니다.")
        return

    # 중요도 순 정렬
    dart_news.sort(key=lambda x: x.get("importance", 0), reverse=True)

    # 메시지 만들기 (상위 10개만)
    lines = ["📋 <b>[DART 공시]</b>", ""]

    for i, item in enumerate(dart_news[:10], 1):
        company = item.get("company", "")
        title = item.get("title", "")
        date = item.get("date", "")
        score = item.get("importance", 0)

        # 중요도에 따라 이모지 다르게
        if score >= 80:
            emoji = "🔴"   # 매우 중요
        elif score >= 60:
            emoji = "🟡"   # 보통
        else:
            emoji = "⚪"   # 일반

        lines.append(f"{emoji} <b>{company}</b>")
        lines.append(f"   {title}")
        lines.append(f"   {date} | 중요도 {score}점")
        lines.append("")

    send_message("\n".join(lines))


def _send_rss_briefing(rss_news: list):
    """
    RSS 뉴스를 신문처럼 카테고리별로 묶어서 전송.
    경제 용어에는 AI가 (뜻) 추가.
    """
    if not rss_news:
        send_message("📰 <b>[오늘의 뉴스 브리핑]</b>\n수집된 뉴스가 없습니다.")
        return

    # 중요도 순 정렬 후 상위 20개
    rss_news.sort(key=lambda x: x.get("importance", 0), reverse=True)
    top_articles = rss_news[:20]

    # 카테고리별 분류
    buckets: dict[str, list] = {}
    for item in top_articles:
        cat = _categorize(item.get("title", ""))
        buckets.setdefault(cat, []).append(item)

    ordered_cats = [c[0] for c in _CATEGORIES] + [_OTHER]

    today = date.today().strftime("%m월 %d일")
    lines = [f"📰 <b>[오늘의 뉴스 브리핑] {today}</b>\n"]

    # 출력할 기사 목록 확정 (카테고리당 최대 4개)
    display_items = []
    display_cats = []
    for cat in ordered_cats:
        items = buckets.get(cat)
        if not items:
            continue
        for item in items[:4]:
            display_items.append(item)
            display_cats.append(cat)

    # 제목 전체를 한 번에 AI 처리 (토큰 절약)
    raw_titles = [item.get("title", "") for item in display_items]
    easy_titles = simplify_batch(raw_titles)

    # 카테고리별로 묶어서 출력
    prev_cat = None
    for i, item in enumerate(display_items):
        cat = display_cats[i]
        if cat != prev_cat:
            lines.append(f"\n<b>{cat}</b>")
            prev_cat = cat
        source = item.get("source", "")
        lines.append(f"• [{source}] {easy_titles[i]}")

    send_message("\n".join(lines))


def check_dart_now():
    """
    지금 당장 DART 공시를 확인해서 텔레그램으로 보내는 함수예요.
    장중에 새 공시가 있는지 수시로 확인할 때 씁니다 (F-2 장중 속보).
    """
    dart_news = get_recent_disclosures(days=1)

    if not dart_news:
        print("새 공시 없음")
        return

    # 중요도 높은 공시만 알림 (60점 이상)
    important = [n for n in dart_news if n.get("importance", 0) >= 60]

    if important:
        for item in important[:5]:  # 최대 5개
            msg = (
                f"⚡ <b>공시 알림</b>\n\n"
                f"🏢 {item.get('company', '')}\n"
                f"📄 {item.get('title', '')}\n"
                f"📅 {item.get('date', '')}\n"
                f"🔗 {item.get('url', '')}"
            )
            send_message(msg)
