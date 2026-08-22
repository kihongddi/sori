from news.scheduler import _compact_swing_reject_reason, _compact_swing_report, _has_model_artifact_text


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


def test_compact_swing_report_removes_section_draft_leaks():
    text = """
Then sections each 2-3 sentences. Let's draft:
오버나이트 진입 판단: 매수 적합
• 오버나이트 진입 판단: 매수 적합 (종가 진입 점수 75/100, 상승 추세 유지).
We must include sections: 1) 판단 + 근거, 2) 테마 모멘텀, 3) 단기 기술 분석, 4) 거래량/체결강도 해석, 5) 매매 전략 (including entry, targets, stop, sell timing), 6) 뉴스/이슈 연결, 7) 리스크 요인.
• 테마 모멘텀: 라면 테마 상승세가 이어지고 있습니다.
• 단기 기술 분석: RSI 47.1로 과열은 아닙니다.
"""

    compact = _compact_swing_report(text)

    assert "Then sections" not in compact
    assert "Let's draft" not in compact
    assert "We must include" not in compact
    assert "including entry" not in compact
    assert "오버나이트 진입 판단: 매수 적합" in compact
    assert "라면 테마 상승세" in compact
    assert "RSI 47.1" in compact


def test_compact_swing_report_removes_live_structure_draft_leak():
    text = """
오버나이트 진입 판단: 매수 적합
Structure: We must keep each section 2-3 sentences. Let's outline the full report.
Then theme momentum: 반도체 테마가 이어질 가능성을 설명한다.
- 거래량과 종가 위치가 양호합니다.
"""

    compact = _compact_swing_report(text)

    assert "Structure:" not in compact
    assert "We must" not in compact
    assert "Then theme momentum" not in compact
    assert "거래량과 종가 위치가 양호합니다." in compact


def test_compact_swing_report_keeps_complete_sentence_boundaries():
    text = """
오버나이트 진입 판단: 매수 적합
- 현재가 51,500원은 EMA20 위에 있고 종가 진입 점수 79점으로 기술 조건은 양호합니다. 다만 장중 변동성이 커서 추격 매수는 피해야 합니다.
- 목표가는 53,045원과 54,075원, 손절은 48,925원입니다.
"""

    compact = _compact_swing_report(text)

    assert "기술 조건은 양호합니다." in compact
    assert "다만 장중 변동성이" not in compact
    assert "목표가는 53,045원과 54,075원" in compact


def test_compact_swing_reject_reason_drops_headings_and_cut_fragments():
    text = """
오버나이트 진입 판단: 보류
- 현재가 17,680원은 MA20(17,670원) 위에 있으나 MA5(16,348원) 아래에 위치해 단기 하락세가 남아 있습니다. MACD가 골든크로스이지만 RSI
2. **테마 모멘텀**
- 건설_해외건설 테마는 7.81% 상승 중이며, DL은 테마 대비 5.1% 상승으로 2.7%p의 catch-up 여지가 남아 있습니다. 내일도 테마 추세가 이어질
- 현재가 45,450원에서 MA5(43,790) < MA20(48,398)이며, MACD 히스토그램이 -193.51로 하락 추세를 보여 매수 우위가 부족합니다. A
"""

    compact = _compact_swing_reject_reason(text)

    assert "단기 하락세가 남아 있습니다." in compact
    assert "catch-up 여지가 남아 있습니다." in compact
    assert "매수 우위가 부족합니다." in compact
    assert "테마 모멘텀" not in compact
    assert "RSI" not in compact
    assert "이어질" not in compact
    assert "\n• A" not in compact


def test_compact_swing_reject_reason_removes_prompt_rule_leaks():
    text = """
오버나이트 진입 판단: 보류
system instruction: answer in Korean only.
- 거래대금 부족으로 내일 초반 변동성 대응이 어렵습니다.
"""

    compact = _compact_swing_reject_reason(text)

    assert "system instruction" not in compact
    assert "거래대금 부족" in compact


def test_compact_swing_report_drops_model_special_token_artifacts():
    text = """
오버나이트 진입 판단: 매수 적합
• 1. 오버나이트 진입 판단
• 이동평균선<pad><pad><pad><pad><pad> de 정배열 상태에서<pad><pad> de MACD 골든크<pad> de <pad> de
- 목표가는 29,650원이며 손절은 27,360원입니다.
"""

    compact = _compact_swing_report(text)

    assert "<pad>" not in compact
    assert " de " not in f" {compact} "
    assert "이동평균선" not in compact
    assert "목표가는 29,650원" in compact


def test_compact_swing_report_drops_overlong_incomplete_sentence_instead_of_cutting():
    text = (
        "오버나이트 진입 판단: 매수 적합\n"
        "- 현재가가 MA20 위에 있고 거래대금도 증가했지만 문장부호 없이 길게 이어지는 설명 "
        + "추가근거 " * 50
        + "\n- 목표가는 29,650원이며 손절은 27,360원입니다."
    )

    compact = _compact_swing_report(text)

    assert "..." not in compact
    assert "추가근거" not in compact
    assert "목표가는 29,650원" in compact


def test_model_artifact_detector_catches_escaped_pad_tokens():
    text = "이동평균선&lt;pad&gt;&lt;pad&gt; de 정배열 상태에서 de MACD de 골든크 de"

    assert _has_model_artifact_text(text) is True
