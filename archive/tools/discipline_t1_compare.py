"""Compare SORI T+1 results before/after the new guidance layer.

The core recommendation score was not changed. Therefore this report compares:
1) before: every judged SORI recommendation by the existing T+1 result
2) after: the same recommendations grouped by the new guidance layer

This lets us see whether the added guidance separates "go", "observe", and
"short-exit only" places without pretending the historical score changed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_INPUT = ROOT / "data" / "backtest_compare_2025-01-01_2026-05-20.json"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stock.sori_discipline import analyze_entry_discipline


def _load_payload(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _df_from_tail(tail: list[dict]) -> pd.DataFrame:
    rows = []
    for item in tail or []:
        try:
            rows.append(
                {
                    "date": pd.Timestamp(item["date"]),
                    "Open": float(item["Open"]),
                    "High": float(item["High"]),
                    "Low": float(item["Low"]),
                    "Close": float(item["Close"]),
                    "Volume": float(item["Volume"]),
                }
            )
        except Exception:
            continue
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows).set_index("date").sort_index()
    return df[["Open", "High", "Low", "Close", "Volume"]]


def _classify(analysis: dict[str, Any]) -> tuple[str, str]:
    flags = analysis.get("flags") or {}
    if flags.get("chasing_risk"):
        return "short_exit", "들어가더라도 짧게 정리할 자리"
    if flags.get("observe_only") or flags.get("needs_breakout"):
        return "observe", "관심만 두고 확인할 자리"
    return "go", "기존 기준대로 진행 가능한 자리"


def _is_judged(row: dict[str, Any]) -> bool:
    return row.get("outcome") in ("승", "패", "청산")


def _stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    judged = [r for r in rows if _is_judged(r)]
    total = len(judged)
    wins = sum(1 for r in judged if r.get("outcome") == "승")
    liquidations = sum(1 for r in judged if r.get("outcome") == "청산")
    losses = total - wins - liquidations
    returns = [float(r.get("return_pct") or 0) for r in judged]
    hit_3 = sum(1 for r in judged if ((r.get("detail") or {}).get("t1_eval") or {}).get("hit_t1"))
    hit_5 = sum(1 for r in judged if ((r.get("detail") or {}).get("t1_eval") or {}).get("hit_t2"))
    stop = sum(1 for r in judged if int(r.get("hit_stop") or 0))
    return {
        "trade_count": total,
        "wins": wins,
        "losses": losses,
        "liquidations": liquidations,
        "win_rate_pct": round(wins / total * 100, 2) if total else 0.0,
        "avg_return_pct": round(sum(returns) / total, 4) if total else 0.0,
        "cumulative_simple_return_pct": round(sum(returns), 4),
        "hit_3pct_rate_pct": round(hit_3 / total * 100, 2) if total else 0.0,
        "hit_5pct_rate_pct": round(hit_5 / total * 100, 2) if total else 0.0,
        "stop_touch_rate_pct": round(stop / total * 100, 2) if total else 0.0,
    }


def build_comparison(input_path: Path) -> dict[str, Any]:
    payload = _load_payload(input_path)
    rows = [dict(r) for r in payload.get("rows") or [] if _is_judged(r)]
    enriched: list[dict[str, Any]] = []

    for row in rows:
        detail = row.get("detail") or {}
        stock = dict(detail.get("pick_snapshot") or {})
        entry_trace = detail.get("entry_trace") or {}
        df = _df_from_tail(detail.get("ohlcv_rec_tail") or [])
        analysis = analyze_entry_discipline(
            df,
            stock,
            current_price=stock.get("current_price") or entry_trace.get("final_entry_price"),
        )
        group, group_label = _classify(analysis)
        row["after_guidance"] = {
            "group": group,
            "group_label": group_label,
            "summary": analysis.get("summary", ""),
            "notes": analysis.get("notes", []),
            "flags": analysis.get("flags", {}),
        }
        enriched.append(row)

    groups = {
        "go": [r for r in enriched if r["after_guidance"]["group"] == "go"],
        "observe": [r for r in enriched if r["after_guidance"]["group"] == "observe"],
        "short_exit": [r for r in enriched if r["after_guidance"]["group"] == "short_exit"],
    }
    tradable_after = groups["go"] + groups["short_exit"]

    return {
        "source_file": str(input_path),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "period": {
            "since": payload.get("since"),
            "until": payload.get("until"),
            "actual_data_note": "입력 파일에 저장된 실제 SORI 추천 기록만 사용",
        },
        "important_note": (
            "이번 단계는 점수와 추천 제외 기준을 바꾸지 않았으므로 전체 T+1 성적은 전후가 같다. "
            "비교의 핵심은 새 판단 레이어가 같은 추천을 어떤 그룹으로 나눴고, "
            "각 그룹의 T+1 성적이 어땠는지다."
        ),
        "before_all_sori_t1": _stats(enriched),
        "after_same_recommendations_sori_t1": _stats(enriched),
        "after_if_observe_group_skipped": _stats(tradable_after),
        "skipped_observe_group": _stats(groups["observe"]),
        "groups": {
            "go": _stats(groups["go"]),
            "short_exit": _stats(groups["short_exit"]),
            "observe": _stats(groups["observe"]),
        },
        "rows": enriched,
    }


def _fmt_stats(s: dict[str, Any]) -> str:
    return (
        f"{s.get('trade_count', 0)}건 / 승률 {s.get('win_rate_pct', 0)}% / "
        f"평균 {s.get('avg_return_pct', 0):+g}% / 단순합 {s.get('cumulative_simple_return_pct', 0):+g}% / "
        f"-5% 터치 {s.get('stop_touch_rate_pct', 0)}%"
    )


def render_markdown(report: dict[str, Any]) -> str:
    before = report["before_all_sori_t1"]
    after_same = report["after_same_recommendations_sori_t1"]
    after_skip = report["after_if_observe_group_skipped"]
    skipped = report["skipped_observe_group"]
    groups = report["groups"]

    lines = [
        "# SORI 판단 적용 전후 T+1 비교",
        "",
        "## 먼저 결론",
        "",
        "- 이번에 추가한 판단 레이어는 아직 점수와 추천 제외 기준을 바꾸지 않았다.",
        "- 그래서 전체 추천을 그대로 보면 적용 전후 T+1 숫자는 같다.",
        "- 의미 있는 비교는 같은 추천 50건을 새 기준으로 나눴을 때, 조심해야 한다고 본 그룹의 성적이 정말 나빴는지다.",
        "",
        "## 전체 비교",
        "",
        "| 구분 | T+1 결과 | 해석 |",
        "|---|---|---|",
        f"| 적용 전: 기존 SORI 전체 | {_fmt_stats(before)} | 모든 추천을 그대로 탄 기준 |",
        f"| 적용 후: 추천은 그대로 | {_fmt_stats(after_same)} | 아직 점수/제외 기준을 안 바꿨기 때문에 동일 |",
        f"| 적용 후: 관찰 그룹을 안 샀다고 가정 | {_fmt_stats(after_skip)} | 새 판단을 실제 매수 필터처럼 쓴 가정 |",
        f"| 관찰이라 보고 건너뛴 그룹 | {_fmt_stats(skipped)} | 이 그룹이 나쁘면 판단 레이어가 보호막 역할 |",
        "",
        "## 새 판단이 나눈 그룹",
        "",
        "| 그룹 | 의미 | T+1 결과 |",
        "|---|---|---|",
        f"| 진행 가능 | 기존 기준대로 들어가도 무리가 적은 자리 | {_fmt_stats(groups['go'])} |",
        f"| 짧게 정리 | 들어가더라도 다음날 아침 수익 구간에서 욕심 줄일 자리 | {_fmt_stats(groups['short_exit'])} |",
        f"| 관찰 | 관심만 두고 전고점 돌파나 종가 유지 확인이 필요한 자리 | {_fmt_stats(groups['observe'])} |",
        "",
        "## 쉬운 해석",
        "",
        "- 적용 전 SORI는 모든 추천을 같은 무게로 봤다.",
        "- 적용 후 SORI는 추천 자체를 바꾸진 않지만, '이건 바로 살 자리', '이건 수익 나면 짧게', '이건 관찰'로 말을 나눌 수 있다.",
        "- 이번 저장 추천 기록에서는 관찰 그룹을 빼면 평균 수익률이 어떻게 바뀌는지로 판단 레이어의 실전 가치를 본다.",
        "- 다음 단계에서 점수나 제외 기준까지 바꾸면 그때는 진짜 수익률 전후 비교가 가능하다.",
        "",
        "## 원자료",
        "",
        f"- 입력: `{report.get('source_file')}`",
        f"- 기간: `{report.get('period', {}).get('since')}` ~ `{report.get('period', {}).get('until')}`",
        f"- 생성시각: `{report.get('generated_at')}`",
        "",
    ]
    return "\n".join(lines)


def write_outputs(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    since = report["period"]["since"]
    until = report["period"]["until"]
    stem = f"sori_guidance_t1_compare_{since}_{until}"
    json_path = output_dir / f"{stem}.json"
    md_path = output_dir / f"{stem}.md"
    with json_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(report, ensure_ascii=False, indent=2))
    with md_path.open("w", encoding="utf-8-sig", newline="\n") as f:
        f.write(render_markdown(report))
    return json_path, md_path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()

    report = build_comparison(args.input)
    json_path, md_path = write_outputs(report, args.output_dir)
    print(json.dumps({"json": str(json_path), "md": str(md_path), "summary": report["after_if_observe_group_skipped"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
