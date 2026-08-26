"""V3 recommendation research metrics with leakage and data-quality guardrails.

This module does not choose production recommendations.  It turns an existing
historical candidate payload into an auditable baseline so a future V3 selector
cannot look good merely because of corporate-action price gaps, a best-price
exit, or in-sample optimisation.
"""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from stock.trade_review import estimated_domestic_net_return_pct


@dataclass(frozen=True)
class V3AuditConfig:
    primary_return_field: str = "open_return_pct"
    comparison_return_field: str = "return_pct"
    anomaly_abs_return_pct: float = 30.0
    friction_scenarios_pct: tuple[float, ...] = (0.0, 0.15, 0.30, 0.50)
    split_ratios: tuple[float, float, float] = (0.60, 0.20, 0.20)
    min_non_runner_share_pct: float = 15.0


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _round(value: float, digits: int = 4) -> float:
    return round(float(value), digits)


def _row_net_return(row: dict, return_field: str, *, extra_cost_pct: float = 0.0) -> float | None:
    gross = _number(row.get(return_field))
    if gross is None:
        return None
    return estimated_domestic_net_return_pct(
        gross,
        market_tag=row.get("market_tag") or "[KRX]",
        trade_date=row.get("eval_date") or row.get("rec_date"),
    ) - float(extra_cost_pct)


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lo = math.floor(position)
    hi = math.ceil(position)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (position - lo)


def _trimmed_mean(values: list[float], proportion: float = 0.05) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    trim = int(len(ordered) * proportion)
    kept = ordered[trim:-trim] if trim and len(ordered) > trim * 2 else ordered
    return sum(kept) / len(kept)


def _max_drawdown(daily_returns_pct: Iterable[float]) -> float:
    equity = 1.0
    peak = 1.0
    worst = 0.0
    for value in daily_returns_pct:
        equity *= max(0.0, 1.0 + float(value) / 100.0)
        peak = max(peak, equity)
        if peak > 0:
            worst = min(worst, (equity / peak - 1.0) * 100.0)
    return worst


def _return_summary(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {
            "count": 0,
            "avg_pct": 0.0,
            "median_pct": 0.0,
            "trimmed_mean_5pct": 0.0,
            "win_rate_pct": 0.0,
            "p10_pct": 0.0,
            "p90_pct": 0.0,
            "worst_5pct_avg": 0.0,
        }
    worst_n = max(1, math.ceil(len(values) * 0.05))
    ordered = sorted(values)
    return {
        "count": len(values),
        "avg_pct": _round(sum(values) / len(values)),
        "median_pct": _round(statistics.median(values)),
        "trimmed_mean_5pct": _round(_trimmed_mean(values)),
        "win_rate_pct": _round(sum(v > 0 for v in values) / len(values) * 100.0, 2),
        "p10_pct": _round(_percentile(values, 0.10)),
        "p90_pct": _round(_percentile(values, 0.90)),
        "worst_5pct_avg": _round(sum(ordered[:worst_n]) / worst_n),
    }


def _strategy_summary(rows: list[dict], *, return_field: str, friction_pct: float) -> dict:
    adjusted: list[float] = []
    per_day: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        value = _row_net_return(row, return_field, extra_cost_pct=friction_pct)
        if value is None:
            continue
        adjusted.append(value)
        per_day[str(row["rec_date"])].append(value)

    daily_values = [sum(per_day[d]) / len(per_day[d]) for d in sorted(per_day)]
    row_summary = _return_summary(adjusted)
    daily_summary = _return_summary(daily_values)
    compound = 1.0
    for value in daily_values:
        compound *= max(0.0, 1.0 + value / 100.0)
    daily_summary.update(
        {
            "compound_return_pct": _round((compound - 1.0) * 100.0),
            "max_drawdown_pct": _round(_max_drawdown(daily_values)),
        }
    )
    return {
        "friction_pct": friction_pct,
        "row_level": row_summary,
        "daily_equal_weight": daily_summary,
    }


def _chronological_splits(dates: list[str], ratios: tuple[float, float, float]) -> dict[str, list[str]]:
    if not dates:
        return {"train": [], "validation": [], "test": []}
    total = len(dates)
    train_n = max(1, int(total * ratios[0]))
    validation_n = max(1, int(total * ratios[1])) if total >= 3 else 0
    if train_n + validation_n >= total:
        validation_n = max(0, total - train_n - 1)
    return {
        "train": dates[:train_n],
        "validation": dates[train_n : train_n + validation_n],
        "test": dates[train_n + validation_n :],
    }


def _bin_summary(
    rows: list[dict],
    *,
    field: str,
    return_field: str,
    bins: tuple[tuple[str, float, float], ...],
) -> list[dict]:
    result: list[dict] = []
    for label, low, high in bins:
        values = [
            float(value)
            for row in rows
            for value in [_row_net_return(row, return_field)]
            if _number(row.get(field)) is not None
            and low <= float(row[field]) < high
            and value is not None
        ]
        result.append({"label": label, **_return_summary(values)})
    return result


def audit_v3_dataset(payload: dict, config: V3AuditConfig | None = None) -> dict:
    """Audit an optimiser payload and return the fixed V3 evaluation contract."""
    config = config or V3AuditConfig()
    source_rows = payload.get("candidate_rows")
    if not isinstance(source_rows, list):
        raise ValueError("candidate_rows must be a list")

    required = ("rec_date", "stock_code", config.primary_return_field)
    invalid_reasons: Counter[str] = Counter()
    duplicates = 0
    valid_rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in source_rows:
        if not isinstance(item, dict):
            invalid_reasons["not_an_object"] += 1
            continue
        missing = [field for field in required if not str(item.get(field, "")).strip()]
        if missing:
            invalid_reasons[f"missing_{missing[0]}"] += 1
            continue
        if _number(item.get(config.primary_return_field)) is None:
            invalid_reasons["invalid_primary_return"] += 1
            continue
        key = (str(item["rec_date"]), str(item["stock_code"]).zfill(6))
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        row = dict(item)
        row["stock_code"] = key[1]
        valid_rows.append(row)

    anomalous = [
        row
        for row in valid_rows
        if abs(float(row[config.primary_return_field])) > config.anomaly_abs_return_pct
    ]
    clean_rows = [row for row in valid_rows if row not in anomalous]
    clean_rows.sort(key=lambda row: (str(row["rec_date"]), str(row["stock_code"])))

    stock_diffs = [
        float(row["stock_diff"])
        for row in clean_rows
        if _number(row.get("stock_diff")) is not None
    ]
    non_runner_count = sum(value < 2.0 for value in stock_diffs)
    non_runner_share = non_runner_count / len(stock_diffs) * 100.0 if stock_diffs else 0.0
    has_decliners = any(value <= 0.0 for value in stock_diffs)
    universe_is_broad = non_runner_share >= config.min_non_runner_share_pct and has_decliners

    dates = sorted({str(row["rec_date"]) for row in clean_rows})
    splits = _chronological_splits(dates, config.split_ratios)
    split_stats: dict[str, dict] = {}
    for name, split_dates in splits.items():
        allowed = set(split_dates)
        split_rows = [row for row in clean_rows if str(row["rec_date"]) in allowed]
        split_stats[name] = {
            "date_range": [split_dates[0], split_dates[-1]] if split_dates else [],
            "day_count": len(split_dates),
            "metrics_after_official_costs": _strategy_summary(
                split_rows,
                return_field=config.primary_return_field,
                friction_pct=0.0,
            ),
        }

    scenarios = {
        f"friction_{friction:.2f}pct": _strategy_summary(
            clean_rows,
            return_field=config.primary_return_field,
            friction_pct=friction,
        )
        for friction in config.friction_scenarios_pct
    }
    primary_clean = [value for row in clean_rows if (value := _row_net_return(row, config.primary_return_field)) is not None]
    primary_valid = [value for row in valid_rows if (value := _row_net_return(row, config.primary_return_field)) is not None]
    comparison_clean = [
        value
        for row in clean_rows
        if (value := _row_net_return(row, config.comparison_return_field)) is not None
    ]
    dataset_summary = payload.get("dataset_summary") or {}
    expected_days = int(dataset_summary.get("trading_days") or len(dates))

    readiness_reasons: list[str] = []
    if not universe_is_broad:
        readiness_reasons.append(
            "후보군에 보합·하락·눌림목 표본이 부족해 상승 추격형과 비추격형을 공정하게 비교할 수 없음"
        )
    if anomalous:
        readiness_reasons.append("기업행사 또는 비조정 가격으로 의심되는 급격한 가격 단절이 포함되어 있었음")
    if not splits["test"]:
        readiness_reasons.append("독립 최종검증 구간이 없음")

    return {
        "format_version": "sori_v3_research_audit_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_period": {
            "since": payload.get("since"),
            "until": payload.get("until"),
        },
        "config": asdict(config),
        "data_quality": {
            "source_rows": len(source_rows),
            "valid_unique_rows": len(valid_rows),
            "clean_rows": len(clean_rows),
            "invalid_rows": sum(invalid_reasons.values()),
            "invalid_reasons": dict(invalid_reasons),
            "duplicate_rows": duplicates,
            "anomaly_rows_excluded": len(anomalous),
            "anomaly_codes": dict(Counter(str(row["stock_code"]) for row in anomalous)),
            "observed_recommendation_days": len(dates),
            "expected_trading_days": expected_days,
            "zero_candidate_days": max(0, expected_days - len(dates)),
        },
        "universe_audit": {
            "stock_diff_count": len(stock_diffs),
            "min_stock_diff_pct": _round(min(stock_diffs)) if stock_diffs else None,
            "max_stock_diff_pct": _round(max(stock_diffs)) if stock_diffs else None,
            "under_2pct_count": non_runner_count,
            "under_2pct_share_pct": _round(non_runner_share, 2),
            "has_flat_or_declining_candidates": has_decliners,
            "broad_enough_for_v3_comparison": universe_is_broad,
        },
        "return_distortion": {
            "primary_raw_with_anomalies": _return_summary(primary_valid),
            "primary_clean": _return_summary(primary_clean),
            "optimistic_window_clean": _return_summary(comparison_clean),
            "avg_optimistic_minus_primary_pct": _round(
                (sum(comparison_clean) / len(comparison_clean) if comparison_clean else 0.0)
                - (sum(primary_clean) / len(primary_clean) if primary_clean else 0.0)
            ),
        },
        "friction_scenarios": scenarios,
        "chronological_splits": split_stats,
        "feature_evidence": {
            "day_gain_bins": _bin_summary(
                clean_rows,
                field="stock_diff",
                return_field=config.primary_return_field,
                bins=(
                    ("under_3", -999.0, 3.0),
                    ("3_to_5", 3.0, 5.0),
                    ("5_to_7", 5.0, 7.0),
                    ("7_to_10", 7.0, 10.0),
                    ("10_to_15", 10.0, 15.0),
                    ("15_plus", 15.0, 999.0),
                ),
            ),
            "volume_ratio_bins": _bin_summary(
                clean_rows,
                field="volume_ratio20",
                return_field=config.primary_return_field,
                bins=(
                    ("under_0_7", 0.0, 0.7),
                    ("0_7_to_1", 0.7, 1.0),
                    ("1_to_1_5", 1.0, 1.5),
                    ("1_5_to_2_5", 1.5, 2.5),
                    ("2_5_plus", 2.5, 999999.0),
                ),
            ),
        },
        "v3_metric_contract": {
            "primary": "추천일 종가 대비 다음 거래일 첫 실제 매도 가능 가격 수익률",
            "cost_rule": "토스 국내주식 수수료·매도세금을 먼저 차감하고 0.00/0.15/0.30/0.50% 추가 비용을 별도 비교",
            "portfolio_rule": "같은 날 추천은 동일 비중으로 묶어 일별 수익률을 계산",
            "robustness": ["중앙값", "5% 절사평균", "수익 거래 비율", "최악 5% 평균", "최대 낙폭"],
            "anti_leakage": "시간순 train/validation/test 분리; test는 최종 1회 확인용",
            "selection_rule": (
                "매 거래일 최소 1종목. 일반 기준 통과 종목이 없으면 데이터 부족·상한가 추격·유동성 부족·명시적 악재를 "
                "제외한 보강 후보 중 별도 완화 기준 최고점 1종목을 선택"
            ),
            "forbidden_primary_metrics": ["09:00~09:10 최고가", "최고가 체결 가정", "이상 가격 포함 단순 평균"],
        },
        "ready_for_v3_optimisation": not readiness_reasons,
        "readiness_reasons": readiness_reasons,
    }


def load_and_audit_v3_dataset(path: str | Path, config: V3AuditConfig | None = None) -> dict:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("dataset root must be an object")
    return audit_v3_dataset(payload, config=config)


def render_v3_audit_markdown(audit: dict) -> str:
    quality = audit["data_quality"]
    universe = audit["universe_audit"]
    distortion = audit["return_distortion"]
    raw = distortion["primary_raw_with_anomalies"]
    clean = distortion["primary_clean"]
    optimistic = distortion["optimistic_window_clean"]

    lines = [
        "# SORI V3 추천 엔진 기초 통계 감사",
        "",
        f"- 자료 기간: {audit['source_period'].get('since')} ~ {audit['source_period'].get('until')}",
        f"- 원본 후보 {quality['source_rows']:,}건 → 검증용 {quality['clean_rows']:,}건",
        f"- 가격 단절 의심 제외: {quality['anomaly_rows_excluded']:,}건 / {quality['anomaly_codes']}",
        f"- V3 최종 최적화 준비: {'가능' if audit['ready_for_v3_optimisation'] else '아직 불가'}",
        "",
        "## 핵심 결론",
        "",
    ]
    if audit["readiness_reasons"]:
        lines.extend(f"- {reason}" for reason in audit["readiness_reasons"])
    else:
        lines.append("- 후보 범위와 검증 구간이 V3 비교에 필요한 최소 조건을 충족했다.")
    lines.extend(
        [
            "- V3의 대표 수익은 다음 날 첫 실제 매도 가능 가격으로 고정한다. 장중 최고가는 보조 정보로만 본다.",
            "- 매 거래일 최소 1종목을 뽑되, V2의 단순 강제 채움 대신 별도 보강 기준을 만들고 독립적으로 검증한다.",
            "",
            "## 기존 통계가 부풀려진 정도",
            "",
            "| 구분 | 건수 | 평균 | 중앙값 | 5% 절사평균 | 승률 |",
            "|---|---:|---:|---:|---:|---:|",
            f"| 첫 가격, 이상치 포함 | {raw['count']:,} | {raw['avg_pct']:+.3f}% | {raw['median_pct']:+.3f}% | {raw['trimmed_mean_5pct']:+.3f}% | {raw['win_rate_pct']:.2f}% |",
            f"| 첫 가격, 이상치 제외 | {clean['count']:,} | {clean['avg_pct']:+.3f}% | {clean['median_pct']:+.3f}% | {clean['trimmed_mean_5pct']:+.3f}% | {clean['win_rate_pct']:.2f}% |",
            f"| 기존 09~10시 평가값 | {optimistic['count']:,} | {optimistic['avg_pct']:+.3f}% | {optimistic['median_pct']:+.3f}% | {optimistic['trimmed_mean_5pct']:+.3f}% | {optimistic['win_rate_pct']:.2f}% |",
            f"| 기존 평가값 - 첫 가격 평균 차이 |  | {distortion['avg_optimistic_minus_primary_pct']:+.3f}%p |  |  |  |",
            "",
            "## 공식 비용 차감 후 추가 비용별 전체 후보군 건강검사",
            "",
            "> 아래 값은 매일 저장된 모든 후보를 같은 비중으로 샀다는 가정이다. V2 또는 V3 추천 전략의 수익률이 아니다.",
            "",
            "| 추가 비용 | 거래일 | 일평균 | 일중앙값 | 양수 일수 비율 | 누적 복리 | 최대 낙폭 |",
            "|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for scenario in audit["friction_scenarios"].values():
        daily = scenario["daily_equal_weight"]
        lines.append(
            f"| {scenario['friction_pct']:.2f}% | {daily['count']:,} | {daily['avg_pct']:+.3f}% | "
            f"{daily['median_pct']:+.3f}% | {daily['win_rate_pct']:.2f}% | "
            f"{daily['compound_return_pct']:+.2f}% | {daily['max_drawdown_pct']:+.2f}% |"
        )
    lines.extend(
        [
            "",
            "## 후보 범위 감사",
            "",
            f"- 당일 등락률 범위: {universe['min_stock_diff_pct']}% ~ {universe['max_stock_diff_pct']}%",
            f"- +2% 미만 후보: {universe['under_2pct_count']:,}건 ({universe['under_2pct_share_pct']:.2f}%)",
            f"- 보합·하락 후보 존재: {'예' if universe['has_flat_or_declining_candidates'] else '아니오'}",
            f"- 전체 거래일 {quality['expected_trading_days']}일 중 저장된 후보가 없는 날: {quality['zero_candidate_days']}일",
            "- 이 표본은 이미 오른 종목 위주이므로, 여기서 나온 구간별 차이를 곧바로 V3 점수로 쓰지 않는다.",
            "",
            "## V3 평가 규칙",
            "",
            "1. 다음 날 첫 실제 매도 가능 가격 수익률을 대표값으로 사용한다.",
            "2. 같은 날 여러 추천은 동일 비중 한 묶음으로 계산한다.",
            "3. 평균뿐 아니라 중앙값·5% 절사평균·최악 5%·최대 낙폭을 함께 통과해야 한다.",
            "4. 시간순 학습/검증/최종시험을 분리하고 최종시험 구간은 점수 조정에 재사용하지 않는다.",
            "5. 기업행사나 비조정 가격으로 의심되는 ±30% 초과 첫 가격 변화는 원자료를 확인할 때까지 제외한다.",
            "6. 매 거래일 최소 1종목을 뽑는다. 일반 기준 통과 종목이 없으면 치명적 위험을 제외한 보강 후보 중 최고점 1종목을 선택한다.",
            "",
            "## 다음 데이터 작업",
            "",
            "- 현재의 넓어진 후보 생성기를 과거 날짜에 다시 실행해 상승·보합·하락·눌림목 후보를 같은 날짜에 함께 저장한다.",
            "- 가격 조정 여부와 실제 첫 체결 가능 가격 출처를 각 행에 기록한다.",
            "- 새 후보 자료가 완성된 뒤에만 V3 점수와 컷을 학습 구간에서 정하고, 검증/최종시험 구간으로 확인한다.",
            "",
        ]
    )
    return "\n".join(lines)


def write_v3_audit_reports(
    audit: dict,
    *,
    json_path: str | Path,
    markdown_path: str | Path,
) -> tuple[Path, Path]:
    json_output = Path(json_path)
    markdown_output = Path(markdown_path)
    json_output.parent.mkdir(parents=True, exist_ok=True)
    markdown_output.parent.mkdir(parents=True, exist_ok=True)
    json_output.write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    markdown_output.write_text(render_v3_audit_markdown(audit), encoding="utf-8", newline="\n")
    return json_output, markdown_output
