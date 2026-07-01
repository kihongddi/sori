"""Operational filter audit helpers for the 15:00 SORI recommendation flow."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from typing import Iterable


REASON_LABELS: tuple[tuple[str, str], ...] = (
    ("상한가 구간", "상한가 구간"),
    ("추격매수 차단", "추격매수 차단"),
    ("추격매수 후순위", "추격매수 후순위"),
    ("당일 +", "당일 급등"),
    ("거래대금 부족", "거래대금 부족"),
    ("거래량 미달", "거래량 미달"),
    ("외국인(", "외인+기관 매도"),
    ("종가 < MA5", "5일선 이탈"),
    ("오버나이트 기술엔진 위험", "오버나이트 위험"),
    ("오버나이트 기술엔진 보류", "오버나이트 보류"),
    ("오버나이트 기술엔진 데이터 부족", "오버나이트 데이터 부족"),
    ("RSI", "RSI 과매수"),
    ("악재 뉴스", "악재 뉴스"),
    ("메인 기준 점수 미달", "메인 점수 미달"),
    ("종가베팅 기대값 부족", "종가베팅 기대값 부족"),
)


def classify_reason(reason: object) -> list[str]:
    """Map raw Korean filter text to stable audit buckets."""
    text = str(reason or "")
    labels: list[str] = []
    for needle, label in REASON_LABELS:
        if needle not in text:
            continue
        if label == "외인+기관 매도" and ("기관(" not in text or "동시 매도" not in text):
            continue
        if label == "RSI 과매수" and "과매수" not in text:
            continue
        labels.append(label)
    return list(dict.fromkeys(labels)) or ["기타"]


def count_reasons(texts: Iterable[object]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for text in texts or []:
        for label in classify_reason(text):
            counts[label] += 1
    return dict(counts.most_common())


def _risk_texts(items: Iterable[dict]) -> list[str]:
    out: list[str] = []
    for item in items or []:
        warnings = item.get("risk_warnings") or []
        if isinstance(warnings, str):
            out.append(warnings)
        else:
            out.extend(str(x) for x in warnings if str(x).strip())
    return out


def _names(items: Iterable[dict], limit: int = 8) -> list[str]:
    names: list[str] = []
    for item in items or []:
        name = str(item.get("name") or item.get("stock_name") or item.get("stock_code") or "").strip()
        if name:
            names.append(name)
        if len(names) >= limit:
            break
    return names


def _main_reason_counts(items: Iterable[dict]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for item in items or []:
        reason = str(item.get("main_selection_reason") or "unknown")
        counts[reason] += 1
    return dict(counts)


def build_filter_audit(
    *,
    mode: str,
    scanned_count: int,
    strict_main_pool: list[dict],
    warning_pool: list[dict],
    blocked_pool: list[dict],
    two_way_main_pool: list[dict],
    risk_pool: list[dict],
    main_selected: list[dict],
    risk_selected: list[dict],
    filtered_out: list[dict],
    thresholds: dict,
) -> dict:
    """Build a serializable audit payload from the actual screener run."""
    blocked_reasons = [str(x.get("reason") or "") for x in filtered_out or []]
    risk_note_counts = count_reasons(_risk_texts(risk_pool))
    selected_risk_note_counts = count_reasons(_risk_texts(risk_selected))
    blocked_reason_counts = count_reasons(blocked_reasons)
    combined_counts = Counter(blocked_reason_counts)
    combined_counts.update(risk_note_counts)

    return {
        "version": "filter_audit_v1",
        "mode": str(mode or ""),
        "scanned_count": int(scanned_count or 0),
        "pool_counts": {
            "strict_main": len(strict_main_pool or []),
            "strict_warning": len(warning_pool or []),
            "strict_blocked": len(blocked_pool or []),
            "two_way_main": len(two_way_main_pool or []),
            "two_way_risk": len(risk_pool or []),
        },
        "main_reason_counts": _main_reason_counts(two_way_main_pool),
        "selected_counts": {
            "main": len(main_selected or []),
            "risk": len(risk_selected or []),
            "total": len(main_selected or []) + len(risk_selected or []),
        },
        "reason_counts": {
            "blocked": blocked_reason_counts,
            "risk_notes": risk_note_counts,
            "selected_risk_notes": selected_risk_note_counts,
            "combined": dict(combined_counts.most_common()),
        },
        "samples": {
            "main_pool": _names(two_way_main_pool),
            "risk_pool": _names(risk_pool),
            "selected_main": _names(main_selected),
            "selected_risk": _names(risk_selected),
            "blocked": [
                {
                    "name": str(x.get("name") or "")[:80],
                    "reason": str(x.get("reason") or "")[:180],
                }
                for x in (filtered_out or [])[:8]
                if isinstance(x, dict)
            ],
        },
        "thresholds": dict(thresholds or {}),
    }


def attach_delivery_result(
    audit: dict | None,
    *,
    approved_main: int,
    approved_risk: int,
    ai_candidate_count: int,
    held_count: int,
    json_count: int,
    db_record_ok_count: int,
    db_date_count: int | None = None,
) -> dict:
    """Add post-AI delivery/storage counts to an audit payload."""
    payload = deepcopy(audit or {})
    sent_total = int(approved_main or 0) + int(approved_risk or 0)
    json_count = int(json_count or 0)
    db_record_ok_count = int(db_record_ok_count or 0)
    db_date_count = db_record_ok_count if db_date_count is None else int(db_date_count or 0)
    payload["delivery"] = {
        "ai_candidate_count": int(ai_candidate_count or 0),
        "approved_main": int(approved_main or 0),
        "approved_risk": int(approved_risk or 0),
        "approved_total": sent_total,
        "held_count": int(held_count or 0),
        "json_count": json_count,
        "db_record_ok_count": db_record_ok_count,
        "db_date_count": db_date_count,
        "storage_match": sent_total == json_count == db_date_count,
    }
    return payload


def _top_lines(counts: dict[str, int], limit: int = 4) -> list[str]:
    ordered = sorted(
        ((str(k), int(v or 0)) for k, v in (counts or {}).items()),
        key=lambda kv: kv[1],
        reverse=True,
    )
    return [f"- {name}: {count}개" for name, count in ordered[:limit] if count > 0]


def format_filter_audit_message(audit: dict | None) -> str:
    """Human-readable Telegram summary. Keep wording to 메인/위험 only."""
    audit = audit or {}
    pools = audit.get("pool_counts") or {}
    selected = audit.get("selected_counts") or {}
    delivery = audit.get("delivery") or {}
    reasons = (audit.get("reason_counts") or {}).get("combined") or {}

    scanned = int(audit.get("scanned_count") or 0)
    pool_main = int(pools.get("two_way_main") or 0)
    pool_risk = int(pools.get("two_way_risk") or 0)
    main_reason_counts = audit.get("main_reason_counts") or {}
    basic_main = int(main_reason_counts.get("basic") or 0)
    strong_main = int(main_reason_counts.get("strong_score") or 0)
    fallback_main = int(main_reason_counts.get("fallback_best") or 0)
    selected_main = int(selected.get("main") or 0)
    selected_risk = int(selected.get("risk") or 0)
    approved_main = int(delivery.get("approved_main", selected_main) or 0)
    approved_risk = int(delivery.get("approved_risk", selected_risk) or 0)
    approved_total = approved_main + approved_risk

    lines = [
        "🧾 <b>[필터 감사]</b>",
        f"스캔 {scanned}개 → 후보 메인 {pool_main} / 위험 {pool_risk}",
        f"선별 {selected_main + selected_risk}개 → 최종 전송 메인 {approved_main} / 위험 {approved_risk}",
    ]

    if pool_main and (strong_main or fallback_main):
        lines.append(
            f"메인 후보 구성: 기본 {basic_main}개 / 보완 {strong_main}개 / 당일 중심 {fallback_main}개"
        )

    if pool_main == 0:
        lines.append("메인 0개: 메인 조건을 동시에 만족한 후보가 없었습니다.")
    elif approved_main == 0:
        lines.append("메인 0개: 후보는 있었지만 AI 점검 또는 저장 단계에서 최종 제외됐습니다.")

    top_reason_lines = _top_lines(reasons)
    if top_reason_lines:
        lines.append("")
        lines.append("<b>탈락/주의 상위 사유</b>")
        lines.extend(top_reason_lines)

    if delivery:
        json_count = int(delivery.get("json_count") or 0)
        db_count = int(delivery.get("db_date_count", delivery.get("db_record_ok_count")) or 0)
        match = "일치" if delivery.get("storage_match") else "불일치"
        lines.append("")
        lines.append(f"<b>저장 확인</b>: 전송 {approved_total} / JSON {json_count} / DB {db_count} ({match})")

    return "\n".join(lines)
