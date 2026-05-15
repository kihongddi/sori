#!/usr/bin/env python3
"""
매 거래일 15시 추천 1회를 가정한 워크포워드(학습용).
- merged(기본): 해당일 daily_recommendations.json 이 있으면 그 items로 T+1 채점,
  없으면 시총 상위 유니버스 중 전일比 +2%↑ 종목 후보 → screen_stocks(as_of) 상위만 채점.
- json_only / screen_only 모드 지원.

예:
  py archive/tools/daily_swing_walkforward.py --since 2026-01-01 --until 2026-05-01
  py archive/tools/daily_swing_walkforward.py --prefer-kiwoom-ohlcv --kiwoom-interval 1.5
  py archive/tools/daily_swing_walkforward.py
  (끝나면 Windows에서 보고서·탐색기 자동 열림 — 끄려면 --no-open)
  (위처럼 날짜 생략 시, 실행 중 프롬프트로 시작일·종료일 입력)
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _open_result_files(highlight: Path) -> None:
    """Windows: 탐색기에서 파일 위치를 보여 주고, 기본 프로그램으로 파일을 연다."""
    highlight = highlight.resolve()
    if not highlight.exists():
        print(f"[보기] 파일이 없습니다: {highlight}", file=sys.stderr)
        return
    if sys.platform == "win32":
        try:
            os.startfile(str(highlight))  # noqa: SLF001
        except OSError as e:
            print(f"[보기] 기본 프로그램으로 파일을 열지 못했습니다: {e}", file=sys.stderr)
        try:
            # explorer는 "/select," 와 경로를 붙인 한 덩어리 인자로 받는 경우가 많다.
            subprocess.Popen(["explorer", "/select," + str(highlight)])
        except OSError as e:
            print(f"[보기] 탐색기에서 파일 위치를 못 보여 줬습니다: {e}", file=sys.stderr)
            try:
                os.startfile(str(highlight.parent))  # noqa: SLF001
            except OSError:
                pass


def main() -> int:
    p = argparse.ArgumentParser(
        description="일자별 오버나이트 추천 워크포워드(승·패·청산 + 상세 JSON/MD)",
    )
    p.add_argument(
        "--since",
        default=None,
        help="시작일 YYYY-MM-DD 또는 YYYYMMDD (생략 시 실행 중 입력)",
    )
    p.add_argument(
        "--until",
        default=None,
        help="종료일 YYYY-MM-DD 또는 YYYYMMDD (생략 시 실행 중 입력)",
    )
    p.add_argument(
        "--mode",
        choices=["merged", "json_only", "screen_only"],
        default="merged",
        help="merged: JSON 우선, 없으면 화면 스크리너(as_of)",
    )
    p.add_argument("--universe-size", type=int, default=200)
    p.add_argument(
        "--prefer-kiwoom-ohlcv",
        action="store_true",
        help="일봉을 키움(ka10081)으로만 가져오기 — 대량 구간에서는 요청 제한에 자주 걸림",
    )
    p.add_argument(
        "--kiwoom-interval",
        type=float,
        default=1.0,
        help="워크포워드 동안 키움 REST 호출 최소 간격(초), 끝나면 원래 값으로 복구 (0.08~5)",
    )
    p.add_argument("--out", default="", help="JSON 경로 (기본 data/daily_swing_walkforward_<since>_<until>.json)")
    p.add_argument(
        "--md-out",
        default="",
        help="상세 마크다운 보고서 경로 (기본: JSON과 같은 이름 .md)",
    )
    p.add_argument("--no-md", action="store_true", help="마크다운 보고서 생성 생략")
    p.add_argument(
        "--no-open",
        action="store_true",
        help="끝난 뒤 탐색기/기본 앱으로 결과 파일 자동 열기 생략(Windows)",
    )
    args = p.parse_args()

    def _coerce_iso_date(s: str | None) -> str | None:
        """YYYY-MM-DD 또는 YYYYMMDD(8자리 숫자)를 YYYY-MM-DD로."""
        if not s:
            return None
        t = s.strip()
        if len(t) == 8 and t.isdigit():
            t = f"{t[:4]}-{t[4:6]}-{t[6:8]}"
        return t[:10] or None

    def _prompt_ymd(label: str) -> str:
        while True:
            try:
                raw = input(f"{label} (YYYY-MM-DD): ").strip()
            except EOFError:
                raw = ""
            if not raw:
                print("날짜가 비어 있습니다.", file=sys.stderr)
                continue
            cand = _coerce_iso_date(raw) or raw[:10]
            try:
                date.fromisoformat(cand)
            except ValueError:
                print("형식이 맞지 않습니다. 예: 2026-01-15 또는 20260115", file=sys.stderr)
                continue
            return cand

    since_s = _coerce_iso_date(args.since) or None
    until_s = _coerce_iso_date(args.until) or None
    if not since_s:
        since_s = _prompt_ymd("시작일")
    if not until_s:
        until_s = _prompt_ymd("종료일")

    since = date.fromisoformat(since_s)
    until = date.fromisoformat(until_s)
    if since > until:
        print("since > until", file=sys.stderr)
        return 2

    from stock.walkforward_daily_swing import (
        run_daily_swing_walkforward,
        write_markdown_report,
        write_report,
    )

    r = run_daily_swing_walkforward(
        since,
        until,
        mode=args.mode,
        universe_size=args.universe_size,
        prefer_kiwoom_ohlcv=args.prefer_kiwoom_ohlcv,
        kiwoom_min_interval_sec=args.kiwoom_interval,
    )
    out_path = Path(args.out) if args.out else (
        ROOT / "data" / f"daily_swing_walkforward_{since.isoformat()}_{until.isoformat()}.json"
    )
    write_report(r, out_path)

    md_path = Path(args.md_out) if args.md_out else out_path.with_suffix(".md")
    md_written = md_path
    if not args.no_md:
        md_written = write_markdown_report(r, md_path)
        if md_written.resolve() != md_path.resolve():
            print(
                f"[알림] 이전 보고서 파일이 다른 프로그램(워드 등)에서 열려 있어 "
                f"새 이름으로 저장했습니다:\n  {md_written}",
                file=sys.stderr,
            )

    print(
        f"[워크포워드] {r['since']}~{r['until']} mode={r['mode']} | "
        f"거래일 {r['trading_days']}일 | 채점 {r['judged_total']}건 | "
        f"승 {r['wins']} 패 {r['losses']} 청산 {r['liquidations']} | "
        f"스킵 {r['skips']} | 승률(채점분모) {r['win_rate_pct']}%"
    )
    print(f"[저장] {out_path}")
    if not args.no_md:
        print(f"[상세보고서 MD] {md_written}")
    if not args.no_open:
        to_open = md_written if not args.no_md else out_path
        _open_result_files(to_open)
        if sys.platform == "win32":
            print("[보기] 보고서 파일·저장 폴더를 열었습니다(막혀 있으면 위 [보기] 오류 줄을 확인).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
