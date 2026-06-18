from news.scheduler import (
    _buy_snapshot_from_orders,
    _format_20h_recommendation_detail,
    _format_20h_recommendation_summary,
)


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
        "minute_windows": [
            {"start": "15:00", "end": "15:10", "high": 14870, "high_time": "15:06", "low": 14650, "close": 14770, "volume": 10765},
        ],
        "investor": {"foreign": -2585, "inst": 4818},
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

    assert "[20:00 추천 상세 점검 1/1]" in text
    assert "삼영전자" in text
    assert "14,905.89원" in text
    assert "1,182주" in text
    assert "+206원 / +1.40%" in text
    assert "위험 버킷에서 추천가보다 1% 이상 높게 잡혀" in text
    assert "09:00 첫 체결/첫 1분봉 우선" in text
    assert "orderId" not in text


def test_20h_summary_counts_confirmed_seed_and_slippage():
    text = _format_20h_recommendation_summary(
        [_sample_item()],
        [_sample_context()],
        rec_date_iso="2026-06-18",
    )

    assert "추천 1종목: 메인 0 / 위험 1" in text
    assert "토스 매수 확인: 1/1" in text
    assert "투입 시드 확인분: 17,618,760원" in text
    assert "평균 추천가 대비 매수 차이: +1.40%" in text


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
