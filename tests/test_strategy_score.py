from stock import strategy_score as ss


def test_optimized_weights_are_direct_not_renormalized():
    w = ss.normalize_weights()

    assert w == {"news": 0.0, "flow": 25.0, "quant": 5.0, "theme": 50.0, "risk": 20.0}


def test_score_stock_uses_optimized_score_table():
    stock = {
        "volume_ratio20": 3.0,
        "execution_strength": 100.0,
        "inv_foreign": 1,
        "inv_inst": 1,
        "overnight_score": 100.0,
        "theme_diff": 4.0,
        "stock_diff": 8.0,
        "catchup_gap": 8.0,
    }

    good = ss.score_stock(stock, ["수주 계약 승인"])
    risky = ss.score_stock(stock, ["소송"])

    assert good["weights"]["news"] == 0.0
    assert good["weights"]["risk"] == 20.0
    assert good["news"] == 0.0
    assert good["flow"] == 25.0
    assert good["quant"] == 5.0
    assert good["theme"] > 40.0
    assert risky["risk"] < good["risk"]
    assert risky["total"] < good["total"]
