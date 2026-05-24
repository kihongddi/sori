from stock.filter_audit import (
    attach_delivery_result,
    build_filter_audit,
    count_reasons,
    format_filter_audit_message,
)


def test_filter_audit_counts_reasons_and_formats_message():
    blocked = [
        {
            "name": "거래부족전자",
            "reason": "거래량 미달 (20일평균 0.8배); 종가 < MA5(1,000); 오버나이트 기술엔진 위험 (42점)",
        }
    ]
    risk = [
        {
            "name": "급등전자",
            "risk_warnings": ["당일 +13.0% 급등", "오버나이트 기술엔진 위험 (52점)"],
        }
    ]

    audit = build_filter_audit(
        mode="two_way",
        scanned_count=2,
        strict_main_pool=[],
        warning_pool=[],
        blocked_pool=blocked,
        two_way_main_pool=[],
        risk_pool=risk,
        main_selected=[],
        risk_selected=risk,
        filtered_out=blocked,
        thresholds={"main_score_threshold": 39.0},
    )
    audit = attach_delivery_result(
        audit,
        approved_main=0,
        approved_risk=1,
        ai_candidate_count=1,
        held_count=0,
        json_count=1,
        db_record_ok_count=1,
    )

    assert count_reasons([blocked[0]["reason"]])["거래량 미달"] == 1
    assert audit["reason_counts"]["combined"]["오버나이트 위험"] == 2

    message = format_filter_audit_message(audit)
    assert "필터 감사" in message
    assert "메인 0개" in message
    assert "거래량 미달" in message
    assert "전송 1 / JSON 1 / DB 1 (일치)" in message
    assert "고위험" not in message
    assert "초고위험" not in message
    assert "관찰 전용" not in message
