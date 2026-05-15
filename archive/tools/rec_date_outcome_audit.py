#!/usr/bin/env python3
"""
추천일(rec_date) 구간: 미평가 백필, (선택) 이미 평가된 행 재채점, 승·패·청산 집계.
운영과 동일한 로직: stock.backtest.evaluate_pending_for_rec_date, reprice_evaluated_recommendations,
get_outcome_stats_by_rec_date_range.

예:
  py archive/tools/rec_date_outcome_audit.py --since 2026-01-01 --until 2026-05-01
  py archive/tools/rec_date_outcome_audit.py --since 2026-01-01 --until 2026-05-01 --backfill --reprice --sleep-sec 0.2
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parse_date(s: str) -> date:
    return date.fromisoformat(str(s).strip()[:10])


def _daterange_inclusive(since: date, until: date):
    d = since
    while d <= until:
        yield d
        d += timedelta(days=1)


def main() -> int:
    p = argparse.ArgumentParser(description="추천일 구간 승·패·청산 집계 (백필/재채점 옵션)")
    p.add_argument("--since", required=True, help="추천일 하한 YYYY-MM-DD")
    p.add_argument("--until", required=True, help="추천일 상한 YYYY-MM-DD (포함)")
    p.add_argument(
        "--backfill",
        action="store_true",
        help="since~until 각 날짜에 대해 evaluate_pending_for_rec_date 실행 (미평가만)",
    )
    p.add_argument(
        "--reprice",
        action="store_true",
        help="구간 내 evaluated=1 행을 현재 _eval_t1 규칙으로 다시 계산",
    )
    p.add_argument(
        "--sleep-sec",
        type=float,
        default=0.0,
        help="--backfill 시 일자마다 평가 후 대기(초). API 부하 완화용",
    )
    p.add_argument(
        "--out",
        type=str,
        default="",
        help="JSON 저장 경로(미지정 시 data/rec_date_outcome_<since>_<until>.json)",
    )
    args = p.parse_args()

    since_d = _parse_date(args.since)
    until_d = _parse_date(args.until)
    if since_d > until_d:
        print("since 가 until 보다 늦습니다.", file=sys.stderr)
        return 2

    since_iso = since_d.isoformat()
    until_iso = until_d.isoformat()

    from stock.backtest import (
        evaluate_pending_for_rec_date,
        get_outcome_stats_by_rec_date_range,
        reprice_evaluated_recommendations,
    )

    n_repriced = 0
    if args.reprice:
        n_repriced = reprice_evaluated_recommendations(
            since_rec_date_iso=since_iso,
            until_rec_date_iso=until_iso,
        )
        print(f"[reprice] 갱신 시도 완료: {n_repriced}건 (분봉/일봉 조회 실패는 건너뜀)")

    n_backfill_days = 0
    n_backfill_results = 0
    if args.backfill:
        for d in _daterange_inclusive(since_d, until_d):
            iso = d.isoformat()
            results = evaluate_pending_for_rec_date(iso)
            if results:
                n_backfill_days += 1
                n_backfill_results += len(results)
            if args.sleep_sec > 0:
                time.sleep(args.sleep_sec)
        print(
            f"[backfill] 일자 중 평가 발생: {n_backfill_days}일, "
            f"새로 평가된 종목 행: {n_backfill_results}건"
        )

    stats = get_outcome_stats_by_rec_date_range(since_iso, until_iso)

    out_path = Path(args.out) if args.out else (
        ROOT / "data" / f"rec_date_outcome_{since_iso}_{until_iso}.json"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "since": since_iso,
        "until": until_iso,
        "flags": {"backfill": args.backfill, "reprice": args.reprice},
        "reprice_updated_rows": n_repriced if args.reprice else None,
        "stats": stats,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    total = stats["total"]
    wins = stats["wins"]
    losses = stats["losses"]
    liq = stats["liquidations"]
    print(
        f"[집계] 추천일 {since_iso} ~ {until_iso} | "
        f"평가 완료 {total}건 | 승 {wins} | 패 {losses} | 청산 {liq} | "
        f"평균수익률 {stats['avg_return']:+.2f}%"
    )
    if stats.get("by_bucket"):
        print(f"[버킷] {json.dumps(stats['by_bucket'], ensure_ascii=False)}")
    print(f"[저장] {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
