import json
from datetime import date, datetime

from stock.v3_shadow_tracker import (
    build_v3_shadow_comparison,
    evaluate_pending_v3_shadow_days,
    evaluate_v3_shadow_day,
    load_v3_shadow_history,
    record_v3_shadow_approved,
    record_v3_shadow_screen,
)


def _pick(code="000001", entry=100.0, tier="regular"):
    return {
        "stock_code": code,
        "name": code,
        "current_price": entry,
        "stock_diff": 4.0,
        "trading_value": 100_000_000_000,
        "volume_ratio20": 2.0,
        "rsi": 60.0,
        "v3_tier": tier,
        "v3_score": 82.0,
        "v3_axes": {"liquidity": 85.0, "entry": 80.0},
        "news_issues": ["신규 공급 계약", "실적 개선"],
        "news_summary": "직접 뉴스가 확인됨",
        "inv_foreign": 120_000,
        "inv_inst": -30_000,
        "inv_indiv": -90_000,
        "investor_flow_source": "naver",
        "program_net": 45_000_000,
        "program_ratio": 12.5,
        "overnight_technical": {"large": "not persisted"},
    }


def _variant(pick, gain_range=None):
    return {
        "policy": {"regular_threshold": 75.0, "regular_gain_range": gain_range},
        "candidate_count": 20,
        "minimum_pick_satisfied": True,
        "data_unavailable": False,
        "selected": [pick],
        "scored_candidates": [{"large": "not persisted"}],
    }


def test_shadow_screen_persists_compact_variants_without_large_analysis(tmp_path):
    path = tmp_path / "shadow.json"
    pick = _pick()
    record_v3_shadow_screen(
        "2026-01-02",
        v2_screened=[pick],
        v3_variants={
            "score_only": _variant(pick),
            "gain_2_6": _variant(pick, [2.0, 6.0]),
        },
        path=path,
        now=datetime(2026, 1, 2, 15, 0),
    )

    text = path.read_text(encoding="utf-8")
    payload = load_v3_shadow_history(path)
    day = payload["days"]["2026-01-02"]
    assert set(day["v3_variants"]) == {"score_only", "gain_2_6"}
    assert day["v3_variants"]["score_only"]["selected"][0]["entry_price"] == 100.0
    assert day["v3_variants"]["score_only"]["selected"][0]["news_issue_count"] == 2
    assert day["v3_variants"]["score_only"]["selected"][0]["news_summary"] == "직접 뉴스가 확인됨"
    assert day["v3_variants"]["score_only"]["selected"][0]["inv_foreign"] == 120_000
    assert day["v3_variants"]["score_only"]["selected"][0]["investor_flow_source"] == "naver"
    assert day["v3_variants"]["score_only"]["selected"][0]["program_ratio"] == 12.5
    assert "overnight_technical" not in text
    assert "scored_candidates" not in text


def test_approved_update_preserves_shadow_variants(tmp_path):
    path = tmp_path / "shadow.json"
    pick = _pick()
    record_v3_shadow_screen(
        "2026-01-02",
        v2_screened=[pick],
        v3_variants={"score_only": _variant(pick)},
        path=path,
    )
    record_v3_shadow_approved("2026-01-02", [_pick("000002", 200.0)], path=path)

    day = load_v3_shadow_history(path)["days"]["2026-01-02"]
    assert day["v3_variants"]["score_only"]["selected"][0]["stock_code"] == "000001"
    assert day["v2_approved"][0]["stock_code"] == "000002"


def test_shadow_day_uses_first_price_and_cost_for_every_group(tmp_path, monkeypatch):
    path = tmp_path / "shadow.json"
    pick = _pick(entry=100.0)
    record_v3_shadow_screen(
        "2026-01-02",
        v2_screened=[pick],
        v3_variants={
            "score_only": _variant(pick),
            "gain_2_6": _variant(pick, [2.0, 6.0]),
        },
        path=path,
    )
    record_v3_shadow_approved("2026-01-02", [pick], path=path)
    monkeypatch.setattr("stock.backtest.next_market_day", lambda _d: date(2026, 1, 5))

    calls = []

    def load_price(code, eval_date, market):
        calls.append((code, eval_date, market))
        return {
            "first_price": 101.0,
            "source": "test 1분봉",
            "window": "09:00~09:10",
        }

    result = evaluate_v3_shadow_day(
        "2026-01-02",
        path=path,
        as_of=date(2026, 1, 5),
        price_loader=load_price,
    )

    assert result["status"] == "complete"
    assert result["groups"]["v2_approved"]["avg_net_return_pct"] == 0.7
    assert result["groups"]["v3_score_only"]["picks"][0]["first_price"] == 101.0
    assert len(calls) == 1


def test_pending_price_remains_retryable(tmp_path, monkeypatch):
    path = tmp_path / "shadow.json"
    pick = _pick()
    record_v3_shadow_screen(
        "2026-01-02",
        v2_screened=[pick],
        v3_variants={"score_only": _variant(pick)},
        path=path,
    )
    monkeypatch.setattr("stock.backtest.next_market_day", lambda _d: date(2026, 1, 5))

    first = evaluate_v3_shadow_day(
        "2026-01-02",
        path=path,
        as_of=date(2026, 1, 5),
        price_loader=lambda *_args: None,
    )
    assert first["status"] == "partial"
    assert first["groups"]["v3_score_only"]["pending_count"] == 1

    updated = evaluate_pending_v3_shadow_days(
        path=path,
        as_of=date(2026, 1, 5),
        price_loader=lambda *_args: {"first_price": 102.0},
    )
    assert updated == 1
    final = load_v3_shadow_history(path)["days"]["2026-01-02"]["evaluation"]
    assert final["status"] == "complete"
    assert (
        evaluate_pending_v3_shadow_days(
            path=path,
            as_of=date(2026, 1, 6),
            price_loader=lambda *_args: {"first_price": 999.0},
        )
        == 0
    )


def test_comparison_requires_twenty_common_approved_days(tmp_path):
    path = tmp_path / "shadow.json"
    days = {}
    for index in range(20):
        day = f"2026-01-{index + 1:02d}"
        group = lambda value: {"avg_net_return_pct": value}
        days[day] = {
            "evaluation": {
                "groups": {
                    "v2_approved": group(0.1),
                    "v3_score_only": group(0.2),
                    "v3_gain_2_6": group(0.3),
                    "v3_gain_2_6_t80": group(0.25),
                }
            }
        }
    path.write_text(
        json.dumps({"format_version": "sori_v3_shadow_history_v1", "days": days}),
        encoding="utf-8",
    )

    report = build_v3_shadow_comparison(path=path)

    assert report["ready_for_decision"] is True
    assert report["common_days"]["v2_approved_vs_v3_score_only"] == 20
    assert report["common_days"]["v2_approved_vs_v3_gain_2_6_t80"] == 20
    assert report["groups"]["v3_gain_2_6"]["avg_pct"] == 0.3
