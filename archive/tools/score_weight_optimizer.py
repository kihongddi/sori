from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parse_date(value: str) -> date:
    value = str(value).strip()
    if len(value) == 8 and value.isdigit():
        return date.fromisoformat(f"{value[:4]}-{value[4:6]}-{value[6:]}")
    return date.fromisoformat(value)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run SORI score-weight optimizer with strict intraday T+1 evaluation.")
    parser.add_argument("--since", default="2026-01-01")
    parser.add_argument("--until", default=date.today().isoformat())
    parser.add_argument("--universe-size", type=int, default=200)
    parser.add_argument("--max-scan", type=int, default=140)
    parser.add_argument("--max-candidates", type=int, default=45)
    parser.add_argument("--main-n", type=int, default=5)
    parser.add_argument("--high-risk-n", type=int, default=3)
    parser.add_argument("--coarse-step", type=int, default=20)
    parser.add_argument("--fine-top-n", type=int, default=25)
    parser.add_argument("--fine-radius", type=int, default=20)
    parser.add_argument("--fine-step", type=int, default=5)
    parser.add_argument("--out-dir", default=str(ROOT / "data"))
    parser.add_argument("--checkpoint", default="", help="dataset checkpoint path; default is data/score_weight_optimizer_<since>_<until>_checkpoint.json")
    args = parser.parse_args()

    from stock.score_weight_optimizer import run_score_weight_optimizer, write_optimizer_reports

    since = _parse_date(args.since)
    until = _parse_date(args.until)
    checkpoint = Path(args.checkpoint) if args.checkpoint else ROOT / "data" / f"score_weight_optimizer_{since.isoformat()}_{until.isoformat()}_checkpoint.json"

    def progress(message: str):
        print(f"[optimizer] {message}", flush=True)

    payload = run_score_weight_optimizer(
        since,
        until,
        universe_size=args.universe_size,
        max_scan=args.max_scan,
        max_candidates=args.max_candidates,
        main_n=args.main_n,
        high_risk_n=args.high_risk_n,
        coarse_step=args.coarse_step,
        fine_top_n=args.fine_top_n,
        fine_radius=args.fine_radius,
        fine_step=args.fine_step,
        checkpoint_path=checkpoint,
        progress_callback=progress,
    )
    json_path, md_path = write_optimizer_reports(payload, Path(args.out_dir))
    print(f"JSON: {json_path}")
    print(f"MD:   {md_path}")
    best = payload.get("best", {})
    baseline = payload.get("baseline", {})
    print(f"Baseline avg: {baseline.get('stats', {}).get('avg_return_pct')}%")
    print(f"Best avg:     {best.get('stats', {}).get('avg_return_pct')}%")
    print(f"Best weights: {best.get('weights')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
