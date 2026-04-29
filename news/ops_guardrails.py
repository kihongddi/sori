from __future__ import annotations

from datetime import datetime

import pytz

_KST = pytz.timezone("Asia/Seoul")
_ops_counters: dict[str, dict[str, int]] = {}


def ops_day_key(now: datetime | None = None) -> str:
    now = now or datetime.now(tz=_KST)
    today = now.date()
    for old in list(_ops_counters.keys()):
        try:
            old_date = datetime.strptime(str(old), "%Y-%m-%d").date()
            if (today - old_date).days > 30:
                del _ops_counters[old]
        except Exception:
            del _ops_counters[old]
    return now.strftime("%Y-%m-%d")


def ops_inc(counter: str, amount: int = 1) -> None:
    day = ops_day_key()
    box = _ops_counters.setdefault(day, {})
    box[counter] = int(box.get(counter, 0)) + int(amount)


def ops_get(counter: str, day: str | None = None) -> int:
    day_key = day or ops_day_key()
    return int(_ops_counters.get(day_key, {}).get(counter, 0))


def build_ops_summary_text() -> str:
    day = ops_day_key()
    return (
        f"🧪 <b>[운영 가드레일 요약]</b> {day}\n"
        f"- digest 스키마 불일치: {ops_get('digest_schema_mismatch')}\n"
        f"- digest 빈 issues 경고: {ops_get('digest_empty_issues_alert')}\n"
        f"- 뉴스 신선도 경고: {ops_get('news_stale_alert')}\n"
        f"- 반영률 경고: {ops_get('news_reflection_alert')}\n"
        f"- 테마 뉴스 수집 실패: {ops_get('theme_news_collect_fail')}\n"
        f"- 종목 뉴스 수집 실패: {ops_get('stock_news_collect_fail')}\n"
        f"- 실시간 느린 틱: {ops_get('realtime_slow_tick')}\n"
        f"- 실시간 겹침 스킵: {ops_get('realtime_overlap_skip')}"
    )
