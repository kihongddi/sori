from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parse_date(value: str) -> date:
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return date.fromisoformat(f"{text[:4]}-{text[4:6]}-{text[6:]}")
    return date.fromisoformat(text)


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare legacy SORI picks with overnight-edge picks.")
    parser.add_argument("--since", default="2025-01-01")
    parser.add_argument("--until", default=date.today().isoformat())
    parser.add_argument("--universe-size", type=int, default=200)
    parser.add_argument("--max-scan", type=int, default=140)
    parser.add_argument("--max-candidates", type=int, default=45)
    parser.add_argument("--out-dir", default=str(ROOT / "data"))
    parser.add_argument(
        "--checkpoint",
        default="",
        help="default: data/overnight_engine_compare_<since>_<until>_checkpoint.json",
    )
    args = parser.parse_args()

    from stock.overnight_engine_compare import (
        run_overnight_engine_compare,
        write_overnight_engine_compare_reports,
    )

    since = _parse_date(args.since)
    until = _parse_date(args.until)
    checkpoint = (
        Path(args.checkpoint)
        if args.checkpoint
        else ROOT / "data" / f"overnight_engine_compare_{since.isoformat()}_{until.isoformat()}_checkpoint.json"
    )

    def progress(message: str) -> None:
        print(f"[engine-compare] {message}", flush=True)

    payload = run_overnight_engine_compare(
        since,
        until,
        universe_size=args.universe_size,
        max_scan=args.max_scan,
        max_candidates=args.max_candidates,
        checkpoint_path=checkpoint,
        progress_callback=progress,
    )
    json_path, md_path = write_overnight_engine_compare_reports(payload, Path(args.out_dir))
    print(f"JSON: {json_path}")
    print(f"MD:   {md_path}")
    legacy = payload.get("summary", {}).get("legacy", {})
    new = payload.get("summary", {}).get("new", {})
    mixed = payload.get("summary", {}).get("mixed", {})
    best_grid = (payload.get("grid_search") or [{}])[0]
    print(f"Legacy avg: {legacy.get('avg_return_pct')}% / win {legacy.get('win_rate_pct')}%")
    print(f"New avg:    {new.get('avg_return_pct')}% / win {new.get('win_rate_pct')}%")
    print(f"Mixed avg:  {mixed.get('avg_return_pct')}% / win {mixed.get('win_rate_pct')}%")
    if best_grid:
        print(
            "Best grid:  "
            f"{best_grid.get('grid_id')} avg {best_grid.get('stats', {}).get('avg_return_pct')}% "
            f"touch-5 {best_grid.get('stats', {}).get('touch_minus_5pct_rate_pct')}%"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
