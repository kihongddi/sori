# stock/theme_diversify.py
# 15:00 추천 테마 쏠림 완화 — 점수 유도(greedy) + 분산 지표

from __future__ import annotations

from collections import Counter
from typing import Any

def theme_key(stock: dict) -> str:
    value = str(stock.get("theme") or "").strip()
    return value if value not in {"", "N/A", "(테마없음)", "테마 알 수 없음"} else ""


def select_with_theme_diversify(
    pool: list[dict], top_n: int, *, previous=(), score_key: str | None = "screen_score"
) -> list[dict]:
    """점수 또는 이미 정렬된 순서를 따르며 확인된 같은 테마는 한 번만 고른다."""
    seen = {theme_key(s) for s in previous if theme_key(s)}
    selected = []
    ranked = pool if score_key is None else sorted(pool, key=lambda s: float(s.get(score_key) or 0), reverse=True)
    for stock in ranked:
        if len(selected) >= max(0, top_n):
            break
        theme = theme_key(stock)
        if theme and theme in seen:
            continue
        selected.append(dict(stock))
        if theme:
            seen.add(theme)
    return selected


def concentration_stats(picks: list[dict]) -> dict[str, Any]:
    """메인/고위험 등 최종 picks의 테마 집중도."""
    if not picks:
        return {
            "n": 0,
            "unique_themes": 0,
            "max_theme_share": 0.0,
            "max_theme": "",
            "max_theme_count": 0,
            "all_same_theme": False,
            "by_theme": {},
        }
    by_theme: Counter[str] = Counter(theme_key(s) for s in picks)
    n = len(picks)
    top_theme, top_count = by_theme.most_common(1)[0]
    return {
        "n": n,
        "unique_themes": len(by_theme),
        "max_theme_share": round(top_count / n, 3),
        "max_theme": top_theme,
        "max_theme_count": top_count,
        "all_same_theme": top_count == n and n > 1,
        "by_theme": dict(by_theme),
    }


def format_theme_pick_summary(picks: list[dict], *, bucket_label: str = "추천") -> str:
    """텔레그램용 테마별 종목 수 한 줄 요약."""
    if not picks:
        return ""
    by_theme: Counter[str] = Counter(theme_key(s) for s in picks)
    n = len(picks)
    parts = [f"{name} {cnt}종" for name, cnt in by_theme.most_common()]
    st = concentration_stats(picks)
    warn = ""
    if st["max_theme_share"] >= 0.6 and n >= 2:
        warn = (
            f"\n⚠️ <b>테마 분산 주의</b>: '{st['max_theme']}' {st['max_theme_count']}/{n}종 "
            f"({st['max_theme_share']*100:.0f}%) — 한 테마에 비중이 큽니다."
        )
    return (
        f"📂 <b>{bucket_label} 테마 구성</b>: "
        + " · ".join(parts)
        + warn
    )
