from datetime import date
import inspect

from stock import score_weight_optimizer as opt
from stock import strict_intraday as si


def test_parse_intraday_window_rows_reads_naver_ohlc_shape():
    rows = [
        {
            "time": "20260521090000",
            "open": 291000,
            "high": 292500,
            "low": 290000,
            "close": 290500,
            "volume": 100,
        },
        {
            "time": "20260521095900",
            "open": 292000,
            "high": 295000,
            "low": 291500,
            "close": 294000,
            "volume": 200,
        },
    ]

    out = si.parse_intraday_window_rows(rows, base_dt="20260521", source_note="naver_minute_chart")

    assert out is not None
    assert out["start_price"] == 291000
    assert out["window_high"] == 295000
    assert out["window_low"] == 290000
    assert out["window_close"] == 294000


def test_strict_window_falls_back_to_naver_minute_chart(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return [
                {
                    "localDateTime": "20260521090000",
                    "openPrice": 291000,
                    "highPrice": 292500,
                    "lowPrice": 290000,
                    "currentPrice": 290500,
                    "accumulatedTradingVolume": 100,
                }
            ]

    monkeypatch.setattr(si, "_fetch_kiwoom_window", lambda *_args, **_kwargs: (None, ["kiwoom_empty"]))
    monkeypatch.setattr(si.requests, "get", lambda *_args, **_kwargs: FakeResponse())

    out = si.get_strict_t1_intraday_window("005930", date(2026, 5, 21))

    assert out["source"] == "naver"
    assert out["source_note"] == "naver_minute_chart"
    assert out["window_high"] == 292500


def test_zero_volume_sell_window_counts_as_failure(monkeypatch):
    monkeypatch.setattr(
        si,
        "get_strict_t1_intraday_window",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(si.StrictIntradayUnavailable("no bars")),
    )
    monkeypatch.setattr(
        si,
        "_zero_volume_eval_bar",
        lambda *_args, **_kwargs: {"date": "2026-05-07", "volume": 0.0},
    )

    out = si.evaluate_t1_strict_intraday(stock_code="000500", entry_price=100.0, eval_date=date(2026, 5, 7))

    assert out["outcome"] == "매도불가"
    assert out["t1_return"] == -5.0
    assert out["hit_stop"] == 1


def test_optimizer_module_does_not_use_daily_fallback_evaluator():
    src = inspect.getsource(opt)
    assert "_eval_t1_prices_for_rec" not in src
    assert "intraday_missing" not in src


def test_build_optimizer_dataset_requires_strict_intraday(monkeypatch):
    def fake_iter(_since, _until):
        yield date(2026, 1, 2)

    def fake_candidates(*_args, **_kwargs):
        return ([{"stock_code": "005930", "name": "TEST", "stock_diff": 4.0, "current_price": 100.0}], {})

    def fake_screen(candidates, **_kwargs):
        item = dict(candidates[0])
        item.update(
            {
                "bucket": "main",
                "screen_score": 50.0,
                "score_breakdown": {"total": 50.0},
                "news_issues": [],
                "volume_ratio20": 2.0,
                "execution_strength": 80.0,
                "above_ma5": True,
                "rsi": 60.0,
            }
        )
        return {"main": [item], "high_risk": [], "ultra_high_risk": [], "filtered_out": []}

    def fake_eval(**_kwargs):
        return {
            "outcome": "승",
            "t1_return": 4.0,
            "t1_open_return": 1.0,
            "t1_max": 4.0,
            "t1_min": -1.0,
            "hit_t1": 1,
            "hit_t2": 0,
            "hit_stop": 0,
            "t1_open": 101.0,
            "t1_high": 104.0,
            "t1_low": 99.0,
            "t1_close": 103.0,
            "mark_price": 104.0,
            "mh": 9,
            "mmc": 30,
            "source_note": "kiwoom_1min",
        }

    monkeypatch.setattr(opt, "iter_krx_market_days", fake_iter)
    monkeypatch.setattr(opt, "krx_marcap_universe", lambda _n: ("005930",))
    monkeypatch.setattr(opt, "build_momentum_candidates_for_date", fake_candidates)
    monkeypatch.setattr(opt, "screen_stocks", fake_screen)
    monkeypatch.setattr(opt, "evaluate_t1_strict_intraday", fake_eval)

    out = opt.build_optimizer_dataset(date(2026, 1, 2), date(2026, 1, 2), today=date(2026, 1, 5))

    assert out["candidate_rows"] == 1
    assert out["rows"][0]["t1_source"] == "kiwoom_1min"
    assert out["rows"][0]["return_pct"] == 4.0


def test_build_optimizer_dataset_can_include_ultra_high_risk(monkeypatch):
    def fake_iter(_since, _until):
        yield date(2026, 1, 2)

    def fake_candidates(*_args, **_kwargs):
        return ([{"stock_code": "005930", "name": "TEST", "stock_diff": 4.0, "current_price": 100.0}], {})

    def fake_screen(candidates, **_kwargs):
        item = dict(candidates[0])
        item.update(
            {
                "bucket": "ultra_high_risk",
                "legacy_bucket": "ultra_high_risk",
                "screen_score": 50.0,
                "score_breakdown": {"total": 50.0},
                "news_issues": [],
                "volume_ratio20": 0.8,
                "execution_strength": 80.0,
                "above_ma5": False,
                "rsi": 60.0,
                "risk_warnings": ["거래량 미달"],
            }
        )
        return {"main": [], "high_risk": [], "ultra_high_risk": [item], "filtered_out": []}

    def fake_eval(**_kwargs):
        return {
            "outcome": "승",
            "t1_return": 4.0,
            "t1_open_return": 1.0,
            "t1_max": 4.0,
            "t1_min": -1.0,
            "hit_t1": 1,
            "hit_t2": 0,
            "hit_stop": 0,
            "t1_open": 101.0,
            "t1_high": 104.0,
            "t1_low": 99.0,
            "t1_close": 103.0,
            "mark_price": 104.0,
            "mh": 9,
            "mmc": 30,
            "source_note": "kiwoom_1min",
        }

    monkeypatch.setattr(opt, "iter_krx_market_days", fake_iter)
    monkeypatch.setattr(opt, "krx_marcap_universe", lambda _n: ("005930",))
    monkeypatch.setattr(opt, "build_momentum_candidates_for_date", fake_candidates)
    monkeypatch.setattr(opt, "screen_stocks", fake_screen)
    monkeypatch.setattr(opt, "evaluate_t1_strict_intraday", fake_eval)

    out = opt.build_optimizer_dataset(
        date(2026, 1, 2),
        date(2026, 1, 2),
        today=date(2026, 1, 5),
        include_ultra_high_risk=True,
    )

    assert out["candidate_rows"] == 1
    assert out["rows"][0]["legacy_bucket"] == "ultra_high_risk"


def test_two_way_policy_search_balances_main_and_risk():
    rows = [
        {
            "rec_date": "2026-01-02",
            "stock_code": "A",
            "bucket": "main",
            "legacy_bucket": "main",
            "screen_score": 50.0,
            "score_factors": {"news": 0, "flow": 1, "quant": 1, "theme": 1, "risk": 0},
            "stock_diff": 8.0,
            "above_ma5": True,
            "overnight_verdict": "양호",
            "return_pct": 5.0,
            "outcome": "승",
            "hit_target1": 1,
            "hit_target2": 1,
            "hit_stop": 0,
            "open_return_pct": 0,
            "max_pct": 5,
            "min_pct": 0,
        },
        {
            "rec_date": "2026-01-02",
            "stock_code": "B",
            "bucket": "ultra_high_risk",
            "legacy_bucket": "ultra_high_risk",
            "screen_score": 49.0,
            "score_factors": {"news": 0, "flow": 1, "quant": 1, "theme": 0.9, "risk": 0},
            "stock_diff": 18.0,
            "above_ma5": True,
            "overnight_verdict": "위험",
            "return_pct": 4.0,
            "outcome": "승",
            "hit_target1": 1,
            "hit_target2": 0,
            "hit_stop": 0,
            "open_return_pct": 0,
            "max_pct": 4,
            "min_pct": 0,
        },
    ]
    policy = {
        "max_recommendations": 2,
        "min_main": 1,
        "max_risk": None,
        "main_score_threshold": 39.0,
        "main_max_daily_gain": 12.0,
        "require_no_bad_news": False,
        "require_not_sanghan": False,
        "require_liquidity": False,
        "require_above_ma5": True,
        "block_overnight_danger": True,
    }

    selected = opt._select_rows_for_two_way_policy({"2026-01-02": rows}, policy)

    assert [r["two_way_bucket"] for r in selected] == ["main", "risk"]
    assert opt._two_way_stats(selected)["balanced_day_rate_pct"] == 100.0


def test_weight_grid_selects_better_factor_ordering():
    rows = [
        {
            "rec_date": "2026-01-02",
            "bucket": "main",
            "screen_score": 1.0,
            "score_factors": {"news": 1, "flow": 0, "quant": 0, "theme": 0, "risk": 0},
            "return_pct": 5.0,
            "outcome": "승",
            "hit_target1": 1,
            "hit_target2": 1,
            "hit_stop": 0,
            "open_return_pct": 0,
            "max_pct": 5,
            "min_pct": 0,
            "stock_diff": 4,
        },
        {
            "rec_date": "2026-01-02",
            "bucket": "main",
            "screen_score": 2.0,
            "score_factors": {"news": 0, "flow": 1, "quant": 0, "theme": 0, "risk": 0},
            "return_pct": -3.0,
            "outcome": "패",
            "hit_target1": 0,
            "hit_target2": 0,
            "hit_stop": 0,
            "open_return_pct": 0,
            "max_pct": 0,
            "min_pct": -3,
            "stock_diff": 4,
        },
    ]

    results = opt.evaluate_weight_grid(
        rows,
        [{"news": 100, "flow": 0, "quant": 0, "theme": 0, "risk": 0}, {"news": 0, "flow": 100, "quant": 0, "theme": 0, "risk": 0}],
        main_n=1,
        high_risk_n=0,
    )

    assert results[0]["weights"]["news"] == 100
    assert results[0]["stats"]["avg_return_pct"] == 5.0
