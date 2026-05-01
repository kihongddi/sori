import pandas as pd

from stock.overnight_technical import analyze_overnight_setup, format_overnight_card


def _df_from_closes(closes, volumes=None):
    volumes = volumes or [1000] * len(closes)
    return pd.DataFrame(
        {
            "Open": [c * 0.99 for c in closes],
            "High": [c * 1.02 for c in closes],
            "Low": [c * 0.98 for c in closes],
            "Close": closes,
            "Volume": volumes,
        }
    )


def test_overnight_setup_scores_orderly_close_entry_candidate():
    closes = [100 + i * 0.8 for i in range(80)]
    volumes = [1000] * 60 + [1400] * 10 + [2600] * 10
    out = analyze_overnight_setup(_df_from_closes(closes, volumes))

    assert out["score"] >= 62
    assert out["verdict"] in ("종가 진입 적합", "조건부 진입")
    assert out["axes"]["trend"]["score"] > 20
    assert out["levels"]["target_3pct"] > out["levels"]["entry_price"]


def test_overnight_setup_flags_overextended_spike_as_risky():
    closes = [100 + i * 0.2 for i in range(70)] + [150, 170, 190]
    volumes = [1000] * 70 + [5000, 8000, 12000]
    out = analyze_overnight_setup(_df_from_closes(closes, volumes))

    assert out["verdict"] in ("위험", "보류")
    assert any("이격" in flag or "RSI" in flag for flag in out["risk_flags"])


def test_format_overnight_card_contains_strategy_lines():
    out = analyze_overnight_setup(_df_from_closes([100 + i for i in range(60)]))
    card = format_overnight_card(out)

    assert "오버나이트 4축 기술분석" in card
    assert "종가 진입 점수" in card
    assert "매매 기준" in card


def test_format_overnight_card_tolerates_missing_levels():
    out = analyze_overnight_setup(_df_from_closes([100 + i for i in range(60)]))
    out["levels"] = {}

    card = format_overnight_card(out)

    assert "매매 기준" in card
    assert "N/A" in card
