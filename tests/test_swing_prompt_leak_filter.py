from news.scheduler import _compact_swing_reject_reason, _compact_swing_report


def test_compact_swing_report_removes_prompt_rule_leaks():
    text = """
오버나이트 진입 판단: 매수 적합
Do not use Chinese characters.
- 거래량은 아직 약하지만 종가가 5일선 위입니다.
- 목표가는 장초반 첫 상승 구간에서 짧게 봅니다.
한국어로 작성하세요. 한자는 절대 사용하지 마세요.
"""

    compact = _compact_swing_report(text)

    assert "Chinese" not in compact
    assert "한자" not in compact
    assert "거래량은 아직 약하지만" in compact
    assert "목표가는 장초반" in compact


def test_compact_swing_reject_reason_removes_prompt_rule_leaks():
    text = """
오버나이트 진입 판단: 보류
system instruction: answer in Korean only.
- 거래대금 부족으로 내일 초반 변동성 대응이 어렵습니다.
"""

    compact = _compact_swing_reject_reason(text)

    assert "system instruction" not in compact
    assert "거래대금 부족" in compact
