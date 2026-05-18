# stock/theme_diversify.py
# 15:00 추천 테마 쏠림 완화 — 점수 유도(greedy) + 분산 지표

from __future__ import annotations

from collections import Counter
from typing import Any

# 이미 그 테마에서 N개 뽑았을 때 screen_score에 더할 패널티(음수)
_THEME_PENALTY_BY_PRIOR_COUNT = (0.0, -4.0, -10.0, -18.0)


def theme_key(stock: dict) -> str:
    t = str(stock.get("theme") or "").strip()
    return t if t else "(테마없음)"


def theme_diversify_penalty(already_picked_from_theme: int) -> float:
    """already_picked_from_theme: 이번 선택 전, 해당 테마에서 이미 고른 개수."""
    if already_picked_from_theme <= 0:
        return 0.0
    idx = min(already_picked_from_theme, len(_THEME_PENALTY_BY_PRIOR_COUNT) - 1)
    return _THEME_PENALTY_BY_PRIOR_COUNT[idx]


def effective_screen_score(stock: dict, theme_prior_count: int) -> float:
    base = float(stock.get("screen_score") or 0)
    return base + theme_diversify_penalty(theme_prior_count)


def select_with_theme_diversify(pool: list[dict], top_n: int) -> list[dict]:
    """
    점수 순 풀에서 greedy로 top_n 선택.
    같은 테마가 이미 많으면 후보의 유효 점수를 깎아 테마 분산을 유도한다.
    """
    if top_n <= 0 or not pool:
        return []

    remaining = list(pool)
    selected: list[dict] = []
    theme_counts: Counter[str] = Counter()

    while remaining and len(selected) < top_n:
        best_i = -1
        best_eff = -1e9
        for i, s in enumerate(remaining):
            tk = theme_key(s)
            prior = theme_counts.get(tk, 0)
            eff = effective_screen_score(s, prior)
            if eff > best_eff:
                best_eff = eff
                best_i = i
        if best_i < 0:
            break

        pick = remaining.pop(best_i)
        tk = theme_key(pick)
        prior = theme_counts.get(tk, 0)
        pen = theme_diversify_penalty(prior)
        pick = dict(pick)
        pick["theme_diversify_penalty"] = pen
        pick["screen_score_effective"] = float(pick.get("screen_score") or 0) + pen
        theme_counts[tk] += 1
        selected.append(pick)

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
