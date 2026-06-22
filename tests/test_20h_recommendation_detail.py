from news.scheduler import (
    _buy_snapshot_from_orders,
    _format_20h_recommendation_detail,
    _format_20h_recommendation_summary,
    _format_saved_swing_recommendations_summary,
    _seed_allocation_for_recommendations,
    _summarize_orderbook_for_liquidity,
)
import time


def _sample_item():
    return {
        "stock_code": "005680_AL",
        "name": "삼영전자",
        "bucket": "risk",
        "entry_price_locked": 14700,
        "close_price": 14790,
        "screen_score": 55.9,
        "legacy_screen_score": 39.7,
        "overnight_edge_score": 55.9,
        "rsi": 46.5,
        "volume_ratio20": 0.91,
        "trading_value": 2316000000,
        "execution_strength": 11.9,
        "inv_foreign": 17000,
        "inv_inst": 1000,
        "inv_indiv": 0,
        "score_breakdown": {
            "news": 0.0,
            "news_count": 3,
            "weights": {"news": 0.0},
            "factors": {"negative_news_hits": 0},
        },
        "news_issues": ["해외", "성추청", "채비"],
        "risk_warnings": ["거래대금 부족 (23억)", "거래량 미달 (20일평균 0.91배)"],
        "overnight_technical": {
            "axes": {
                "momentum": {"macd": {"histogram": 159.44}},
                "volume_flow": {"volume_ratio5": 3.51},
            },
            "levels": {
                "target_3pct": 15141,
                "target_5pct": 15435,
                "stop_5pct": 13965,
                "resistance_20d_high": 17990,
            },
        },
    }


def _sample_context():
    return {
        "code": "005680",
        "market_tag": "[KRX]",
        "nxt_supported": False,
        "current_price": 14790,
        "buy": {
            "avg_price": 14905.888324,
            "qty": 1182,
            "amount": 17618760,
            "last_at": "2026-06-18 15:19",
        },
        "daily": {
            "ma5": 13948,
            "ma20": 13719,
            "ma60": 14592,
            "volume_ratio5": 3.997,
            "volume_ratio20": 1.041,
            "high20": 17990,
            "close_position_pct": 86.0,
        },
        "orderbook": {},
        "minute_windows": [
            {"start": "15:00", "end": "15:10", "high": 14870, "high_time": "15:06", "low": 14650, "close": 14770, "volume": 10765},
        ],
        "investor": {"foreign": -2585, "inst": 4818, "indiv": 12093, "source": "ka10066"},
        "investor_after": {"foreign": -2585, "inst": 4818, "indiv": 12093, "source": "ka10066"},
        "errors": [],
    }


def test_20h_detail_formats_actual_buy_and_next_day_levels():
    text = _format_20h_recommendation_detail(
        _sample_item(),
        _sample_context(),
        rec_date_iso="2026-06-18",
        index=1,
        total=1,
    )

    assert "[20:00 점검 1/1]" in text
    assert "삼영전자" in text
    assert "시드 100%" in text
    assert "뉴스: 가산 0점" not in text
    assert "매도 D" in text
    assert "10~20%씩 분할" in text
    assert "매수: 14,905.89원" in text
    assert "1,182주" in text
    assert "+206원 / +1.40%" in text
    assert "외국인 +→-" in text
    assert "위험 버킷에서 추천가보다 1% 이상 높게 잡혀" in text
    assert "09:00 첫 체결 우선" in text
    assert "orderId" not in text


def test_20h_summary_counts_confirmed_seed_and_slippage():
    text = _format_20h_recommendation_summary(
        [_sample_item()],
        [_sample_context()],
        rec_date_iso="2026-06-18",
    )

    assert "추천 1종목(메인 0/위험 1)" in text
    assert "시드 100%" in text
    assert "매도 D" in text
    assert "뉴스: 가산 0점" not in text
    assert "매수확인 1/1" in text
    assert "투입 17,618,760원" in text
    assert "평균 괴리 +1.40%" in text
    assert "- 삼영전자\n  시드 100% / 매도 D\n  매수 14,905.89원\n  수급전환 외국인 +→-" in text


def test_buy_snapshot_uses_only_post_recommendation_filled_buys():
    orders = [
        {
            "side": "BUY",
            "orderId": "secret-before",
            "execution": {
                "averageFilledPrice": "14000",
                "filledQuantity": "1",
                "filledAmount": "14000",
                "filledAt": "2026-06-18T14:00:00.000+09:00",
            },
        },
        {
            "side": "BUY",
            "orderId": "secret-after",
            "execution": {
                "averageFilledPrice": "14900",
                "filledQuantity": "2",
                "filledAmount": "29800",
                "filledAt": "2026-06-18T15:10:00.000+09:00",
            },
        },
        {
            "side": "SELL",
            "orderId": "secret-sell",
            "execution": {
                "averageFilledPrice": "15000",
                "filledQuantity": "2",
                "filledAmount": "30000",
                "filledAt": "2026-06-18T15:20:00.000+09:00",
            },
        },
    ]

    from news.scheduler import _parse_kst_datetime

    snap = _buy_snapshot_from_orders(orders, anchor_dt=_parse_kst_datetime("2026-06-18 15:00:00"))

    assert snap["qty"] == 2
    assert snap["avg_price"] == 14900
    assert snap["amount"] == 29800


def test_seed_allocation_uses_all_seed_for_single_pick():
    rows = _seed_allocation_for_recommendations([_sample_item()])

    assert len(rows) == 1
    assert rows[0]["pct"] == 100.0


def test_seed_allocation_sums_to_100_and_penalizes_thin_liquidity():
    liquid = {
        **_sample_item(),
        "stock_code": "000001",
        "screen_score": 60,
        "trading_value": 120_000_000_000,
        "volume_ratio20": 4.0,
        "execution_strength": 120,
        "bucket": "main",
    }
    thin = {
        **_sample_item(),
        "stock_code": "000002",
        "screen_score": 60,
        "trading_value": 2_000_000_000,
        "volume_ratio20": 0.4,
        "execution_strength": 20,
        "bucket": "risk",
    }
    rows = _seed_allocation_for_recommendations([liquid, thin])

    assert round(sum(x["pct"] for x in rows), 1) == 100.0
    assert rows[0]["pct"] > rows[1]["pct"]
    assert rows[1]["profile"]["grade"] in {"C", "D"}


def test_saved_15h_summary_shows_market_seed_and_news_zero_without_good_news_promo(monkeypatch):
    import news.scheduler as scheduler

    monkeypatch.setattr(scheduler, "_is_nxt_code", lambda code: False)
    text = _format_saved_swing_recommendations_summary(
        [_sample_item()],
        rec_date_iso="2026-06-18",
    )

    assert "[15:00 추천]" in text
    assert "[KRX]" in text
    assert "삼영전자(005680)" in text
    assert "시드 100%" in text
    assert "뉴스: 가산 0점" not in text
    assert "뉴스 호재" not in text


def test_orderbook_summary_extracts_spread_and_depth():
    out = _summarize_orderbook_for_liquidity(
        {
            "asks": [{"askPrice": "1010", "askQuantity": "100"}],
            "bids": [{"bidPrice": "1000", "bidQuantity": "60000"}],
        }
    )

    assert round(out["spread_pct"], 2) == 1.0
    assert out["bid_value"] == 60_000_000


def test_recommendation_formatting_stays_fast_for_three_mocked_items():
    items = [
        {**_sample_item(), "stock_code": f"00000{i}", "name": f"테스트{i}"}
        for i in range(3)
    ]
    started = time.perf_counter()
    _seed_allocation_for_recommendations(items)
    for idx, item in enumerate(items, 1):
        _format_20h_recommendation_detail(
            item,
            {**_sample_context(), "code": f"00000{idx}", "buy": {}},
            rec_date_iso="2026-06-18",
            index=idx,
            total=3,
        )

    assert time.perf_counter() - started < 2.0
