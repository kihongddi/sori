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


def test_compact_swing_report_removes_english_reasoning_leak():
    text = """
We need to produce answer in Korean, following constraints: total length 700-900 characters.
• We need to ensure total characters 700-900. Let's aim ~800 characters.
• We need to incorporate data: current price 51500, target +3% 53045, +5% 54075, stop loss -5%.
• We need to evaluate "오버나이트 진입 판단". Based on data: 종가 진입 점수 79/100, current price above EMA.
오버나이트 진입 판단: 매수 적합
- 종가 진입 점수 79점으로 기술 조건은 양호합니다.
- 목표가는 53,045원과 54,075원, 손절은 48,925원입니다.
"""

    compact = _compact_swing_report(text)

    assert "We need" not in compact
    assert "following constraints" not in compact
    assert "current price" not in compact
    assert "Based on data" not in compact
    assert "오버나이트 진입 판단: 매수 적합" in compact
    assert "종가 진입 점수 79점" in compact


def test_compact_swing_reject_reason_removes_prompt_rule_leaks():
    text = """
오버나이트 진입 판단: 보류
system instruction: answer in Korean only.
- 거래대금 부족으로 내일 초반 변동성 대응이 어렵습니다.
"""

    compact = _compact_swing_reject_reason(text)

    assert "system instruction" not in compact
    assert "거래대금 부족" in compact
