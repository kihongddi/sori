from stock.indicators import calc_investor_signal


def test_investor_signal_displays_share_counts_not_zero_eok():
    signal = calc_investor_signal(
        {
            "외국인": "+71,258",
            "기관": "+683",
            "개인": "-72,400",
            "_unit": "주",
        }
    )

    assert "외국인 순매수 +71,258주" in signal["details"]
    assert "기관 순매수 +683주" in signal["details"]
    assert "0억" not in signal["details"]
