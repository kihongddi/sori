#!/usr/bin/env python3
"""daily_recommendations / walkforward JSON에서 테마 집중도 baseline 측정."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stock.theme_diversify import concentration_stats, theme_key  # noqa: E402


def _load_picks_from_daily_rec(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    picks: list[dict] = []
    for day_key, block in data.items():
        if not isinstance(block, dict):
            continue
        for item in block.get("items") or []:
            if isinstance(item, dict):
                row = dict(item)
                row.setdefault("rec_date", day_key)
                picks.append(row)
    return picks


def _load_picks_from_walkforward(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("rows") or []
    out: list[dict] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        snap = (r.get("detail") or {}).get("pick_snapshot") or r
        out.append(
            {
                "rec_date": r.get("rec_date"),
                "name": snap.get("name") or r.get("stock_name"),
                "theme": snap.get("theme") or "",
                "bucket": snap.get("bucket") or r.get("bucket"),
            }
        )
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="테마 집중도 audit")
    p.add_argument("--daily-rec", default=str(ROOT / "data" / "daily_recommendations.json"))
    p.add_argument("--walkforward", default="")
    p.add_argument("--bucket", default="main", help="main|high_risk|all")
    args = p.parse_args()

    picks: list[dict] = []
    src = []
    dr = Path(args.daily_rec)
    if dr.is_file():
        picks.extend(_load_picks_from_daily_rec(dr))
        src.append(str(dr))
    if args.walkforward:
        wf = Path(args.walkforward)
        if wf.is_file():
            picks.extend(_load_picks_from_walkforward(wf))
            src.append(str(wf))

    if args.bucket != "all":
        picks = [x for x in picks if str(x.get("bucket") or "main") == args.bucket]

    if not picks:
        print("no picks found", file=sys.stderr)
        return 1

    # 일자별 메인 5개 단위로 집계 (walkforward는 rec_date로 그룹)
    by_day: dict[str, list[dict]] = {}
    for item in picks:
        d = str(item.get("rec_date") or item.get("date") or "unknown")[:10]
        by_day.setdefault(d, []).append(item)

    all_same = 0
    max_shares: list[float] = []
    for d, day_picks in sorted(by_day.items()):
        st = concentration_stats(day_picks)
        max_shares.append(float(st["max_theme_share"]))
        if st["all_same_theme"]:
            all_same += 1
        print(
            f"{d}: n={st['n']} themes={st['unique_themes']} "
            f"max={st['max_theme']} {st['max_theme_count']}/{st['n']} "
            f"({st['max_theme_share']*100:.0f}%)"
        )

    n_days = len(by_day)
    print("---")
    print(f"sources: {', '.join(src)}")
    print(f"days: {n_days}")
    if max_shares:
        print(f"avg max_theme_share: {sum(max_shares)/len(max_shares)*100:.1f}%")
    print(f"days all_same_theme: {all_same}/{n_days}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
