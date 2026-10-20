"""테마 분산 greedy + strategy_score cap."""

from stock import strategy_score as ss
from stock.theme_diversify import (
    concentration_stats,
    select_with_theme_diversify,
)


def _stock(name: str, theme: str, score: float, theme_diff: float = 5.0, stock_diff: float = 3.0):
    return {
        "name": name,
        "theme": theme,
        "screen_score": score,
        "theme_diff": theme_diff,
        "stock_diff": stock_diff,
        "catchup_gap": theme_diff - stock_diff,
    }


def test_greedy_spreads_same_theme():
    pool = [
        _stock("A1", "로봇", 90),
        _stock("A2", "로봇", 88),
        _stock("A3", "로봇", 87),
        _stock("B1", "바이오", 85),
        _stock("C1", "2차전지", 84),
        _stock("D1", "반도체", 83),
    ]
    naive = sorted(pool, key=lambda x: x["screen_score"], reverse=True)[:5]
    diversified = select_with_theme_diversify(
        sorted(pool, key=lambda x: x["screen_score"], reverse=True), 5
    )
    st_naive = concentration_stats(naive)
    st_div = concentration_stats(diversified)
    assert st_naive["max_theme_count"] >= 3
    assert st_div["unique_themes"] >= 3
    assert st_div["max_theme_count"] <= 2


def test_known_theme_is_excluded_but_unknown_is_not_invented():
    pool = [_stock("A", "로봇", 90), _stock("B", "로봇", 89), _stock("C", "", 88)]
    assert [s["name"] for s in select_with_theme_diversify(pool, 2)] == ["A", "C"]
    assert [s["name"] for s in select_with_theme_diversify(pool, 2, previous=[pool[0]])] == ["C"]


def test_strategy_score_caps_hot_theme_for_all_stocks():
    hot = {"theme_diff": 8.0, "stock_diff": 1.0, "catchup_gap": 7.0}
    mild = {"theme_diff": 8.0, "stock_diff": 6.0, "catchup_gap": 2.0}
    s_hot = ss.score_stock(hot, [])
    s_mild = ss.score_stock(mild, [])
    assert s_mild["theme"] >= s_hot["theme"]


def test_naive_vs_diversified_simulation():
    """walkforward-validate: 동일 풀에서 naive 대비 분산 개선."""
    pool = [
        _stock(f"T{i}", "테마A", 95 - i) for i in range(6)
    ] + [
        _stock(f"U{i}", "테마B", 80 - i) for i in range(4)
    ]
    sorted_pool = sorted(pool, key=lambda x: x["screen_score"], reverse=True)
    naive = sorted_pool[:5]
    div = select_with_theme_diversify(sorted_pool, 5)
    assert concentration_stats(naive)["max_theme_share"] == 1.0
    assert concentration_stats(div)["max_theme_share"] <= 0.6
