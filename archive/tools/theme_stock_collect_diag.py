"""당일 테마·구성종목 수집 진단 (15:00 추천 공백 디버그용)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stock.theme_mapper import (  # noqa: E402
    MIN_THEME_CANDIDATES,
    get_rising_themes,
    get_top_theme_stocks,
)


def main() -> None:
    themes = get_rising_themes(min_diff=3.0, limit=5)
    print(f"=== rising themes (limit=5, min_diff=3) === n={len(themes)}")
    for t in themes:
        print(f"  #{t.get('rank')} {t.get('keyword')} {t.get('diff'):+.1f}% code={t.get('keyword_idx')}")

    stocks = get_top_theme_stocks(top_themes=5, min_theme_diff=3.0, themes=themes)
    unique = len({s.get("theme") for s in stocks})
    print(f"\n=== candidates === n={len(stocks)} unique_themes={unique} min_target={MIN_THEME_CANDIDATES}")
    by_theme: dict[str, int] = {}
    for s in stocks:
        th = str(s.get("theme") or "?")
        by_theme[th] = by_theme.get(th, 0) + 1
    for th, cnt in sorted(by_theme.items(), key=lambda x: -x[1]):
        print(f"  {th}: {cnt}종목")


if __name__ == "__main__":
    main()
