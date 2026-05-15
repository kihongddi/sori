#!/usr/bin/env python3
"""
매 거래일 15시 추천 1회를 가정한 워크포워드(학습용).
- merged(기본): 해당일 daily_recommendations.json 이 있으면 그 items로 T+1 채점,
  없으면 시총 상위 유니버스 중 전일比 +2%↑ 종목 후보 → screen_stocks(as_of) 상위만 채점.
- json_only / screen_only 모드 지원.

예:
  py archive/tools/daily_swing_walkforward.py --since 2026-01-01 --until 2026-05-01
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    p = argparse.ArgumentParser(description="일자별 오버나이트 추천 워크포워드(승·패·청산)")
    p.add_argument("--since", required=True)
    p.add_argument("--until", required=True)
    p.add_argument(
        "--mode",
        choices=["merged", "json_only", "screen_only"],
        default="merged",
        help="merged: JSON 우선, 없으면 화면 스크리너(as_of)",
    )
    p.add_argument("--universe-size", type=int, default=200)
    p.add_argument("--out", default="", help="JSON 경로 (기본 data/daily_swing_walkforward_<since>_<until>.json)")
    args = p.parse_args()

    since = date.fromisoformat(str(args.since)[:10])
    until = date.fromisoformat(str(args.until)[:10])
    if since > until:
        print("since > until", file=sys.stderr)
        return 2

    from stock.walkforward_daily_swing import run_daily_swing_walkforward, write_report

    r = run_daily_swing_walkforward(
        since,
        until,
        mode=args.mode,
        universe_size=args.universe_size,
    )
    out_path = Path(args.out) if args.out else (
        ROOT / "data" / f"daily_swing_walkforward_{since.isoformat()}_{until.isoformat()}.json"
    )
    write_report(r, out_path)

    print(
        f"[워크포워드] {r['since']}~{r['until']} mode={r['mode']} | "
        f"거래일 {r['trading_days']}일 | 채점 {r['judged_total']}건 | "
        f"승 {r['wins']} 패 {r['losses']} 청산 {r['liquidations']} | "
        f"스킵 {r['skips']} | 승률(채점분모) {r['win_rate_pct']}%"
    )
    print(f"[저장] {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
