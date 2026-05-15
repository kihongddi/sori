"""정오 평가 기반 적응 가중치 블렌드."""

from stock import backtest as bt


def test_get_blended_monkeypatch(monkeypatch):
    monkeypatch.setattr(
        bt,
        "get_adaptive_weight_adjustments",
        lambda lookback=40: {
            "news": 1.2,
            "flow": 1.0,
            "quant": 0.9,
            "theme": 1.0,
            "sample": 10,
        },
    )
    out = bt.get_blended_adaptive_weight_adjustments(learn_weight=0.25)
    assert out is not None
    assert out["sample"] == 10
    assert abs(out["news"] - (0.75 + 0.25 * 1.2)) < 1e-9
    assert abs(out["quant"] - (0.75 + 0.25 * 0.9)) < 1e-9


def test_get_blended_none_when_sample_small(monkeypatch):
    monkeypatch.setattr(
        bt,
        "get_adaptive_weight_adjustments",
        lambda lookback=40: {"news": 1.1, "flow": 1.0, "quant": 1.0, "theme": 1.0, "sample": 2},
    )
    assert bt.get_blended_adaptive_weight_adjustments() is None
