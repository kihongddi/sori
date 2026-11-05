"""추천일(rec_date) 구간 집계 get_outcome_stats_by_rec_date_range."""

import json
from datetime import date, datetime

from sqlalchemy.orm import sessionmaker

from stock import backtest as bt


def _make_rec(**kwargs):
    defaults = dict(
        rec_date="2026-02-01",
        stock_code="000001",
        stock_name="테스트",
        theme="",
        bucket="main",
        entry_price=10000.0,
        screen_score=0.0,
        catchup_gap=0.0,
        trading_value=0,
        rsi=50.0,
        volume_ratio=1.0,
        inv_foreign=0,
        inv_inst=0,
        inv_indiv=0,
        risk_warnings="[]",
        stock_diff=0.0,
        trading_hours_json="{}",
        evaluated=1,
        t1_return_pct=1.0,
        t1_hit_stop=0,
        t1_hit_target1=0,
        t1_hit_target2=0,
    )
    defaults.update(kwargs)
    return bt.Recommendation(**defaults)


def test_get_outcome_stats_by_rec_date_range_counts(monkeypatch):
    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()

    sess = bt.SessionLocal()
    sess.add_all(
        [
            _make_rec(rec_date="2026-01-15", t1_return_pct=2.0, t1_hit_stop=0),  # 승
            _make_rec(rec_date="2026-02-01", t1_return_pct=-1.0, t1_hit_stop=0),  # 패
            _make_rec(rec_date="2026-02-01", stock_code="000002", bucket="high_risk", t1_return_pct=-5.0, t1_hit_stop=1),  # -5% 터치지만 패로 집계
            _make_rec(rec_date="2026-02-01", stock_code="000003", bucket="ultra_high_risk", t1_return_pct=3.0, t1_hit_stop=0),  # 과거 버킷은 risk로 합산
            _make_rec(rec_date="2026-06-01", t1_return_pct=9.0, t1_hit_stop=0),  # 범위 밖
            _make_rec(rec_date="2025-12-31", t1_return_pct=1.0, t1_hit_stop=0),  # 범위 밖
        ]
    )
    sess.commit()
    sess.close()

    out = bt.get_outcome_stats_by_rec_date_range("2026-01-01", "2026-05-01")
    assert out["total"] == 4
    assert out["wins"] == 2
    assert out["losses"] == 2
    assert out["liquidations"] == 0
    assert out["stop_touches"] == 1
    assert "main" in out["by_bucket"]
    assert out["by_bucket"]["risk"]["total"] == 2
    assert out["by_bucket"]["risk"]["stop_touches"] == 1


def test_result_outcome_keeps_plain_backtest_return_rule():
    assert bt._result_outcome(6.31, 1) == "승"
    assert bt._result_outcome(-1.0, 1) == "패"


def test_parse_intraday_rows_adds_early_sell_window_high():
    out = bt._parse_intraday_window_rows(
        [
            {"time": "20260527090000", "open": 100, "high": 103, "low": 99, "close": 102},
            {"time": "20260527090900", "open": 102, "high": 105, "low": 101, "close": 104},
            {"time": "20260527093000", "open": 104, "high": 112, "low": 95, "close": 97},
        ],
        base_dt="20260527",
    )
    assert out["window_high"] == 112
    assert out["window_low"] == 95
    assert out["sell_window_high"] == 105
    assert (out["sell_high_hh"], out["sell_high_mm"]) == (9, 9)


def test_parse_intraday_rows_skips_candles_without_trades():
    out = bt._parse_intraday_window_rows(
        [
            {"time": "20261105080100", "open": 80, "high": 200, "low": 10, "close": 80, "volume": 0},
            {"time": "20261105080200", "open": 101, "high": 102, "low": 100, "close": 102, "volume": 10},
            {"time": "20261105080300", "open": 102, "high": 103, "low": 101, "close": 103, "volume": 20},
        ],
        base_dt="20261105", window_start=800, sell_start=800, sell_end=810,
    )

    assert out["start_price"] == 101
    assert out["window_high"] == 103
    assert out["window_low"] == 100
    assert out["window_volume"] == out["sell_window_volume"] == 30


def test_parse_intraday_rows_requires_trades_in_early_window():
    assert bt._parse_intraday_window_rows(
        [
            {"time": "20261105080100", "open": 100, "high": 100, "low": 100, "close": 100, "volume": 0},
            {"time": "20261105081200", "open": 101, "high": 101, "low": 101, "close": 101, "volume": 1},
        ],
        base_dt="20261105", window_start=800, sell_start=800, sell_end=810,
    ) is None


def test_t1_window_compares_actual_prices_from_traded_candles(monkeypatch):
    from stock import toss_api

    calls = []

    def candles(code, day, *, adjusted):
        calls.append((code, day, adjusted))
        return [
            {"time": "20261105080100", "open": 20450, "high": 20450, "low": 20450, "close": 20450, "volume": 0},
            {"time": "20261105080200", "open": 20650, "high": 20650, "low": 20650, "close": 20650, "volume": 72},
        ]

    monkeypatch.delenv("SORI_SKIP_T1_INTRADAY", raising=False)
    monkeypatch.setattr(toss_api, "is_configured", lambda: True)
    monkeypatch.setattr(toss_api, "get_minute_chart_for_date", candles)

    result = bt._get_t1_intraday_window("005500", date(2026, 11, 5), market_tag="[NXT]")

    assert calls == [("005500", date(2026, 11, 5), False)]
    assert result["start_price"] == 20650


def test_t1_kiwoom_fallback_uses_unadjusted_combined_market(monkeypatch):
    from stock import kiwoom_api, toss_api

    calls = []

    def candles(api, endpoint, payload, *, list_key):
        calls.append((api, payload))
        return [
            {"cntr_tm": "20261105080100", "open_pric": "20450", "high_pric": "20450",
             "low_pric": "20450", "cur_prc": "20450", "trde_qty": "0"},
            {"cntr_tm": "20261105080200", "open_pric": "20650", "high_pric": "20650",
             "low_pric": "20650", "cur_prc": "20650", "trde_qty": "72"},
        ]

    monkeypatch.delenv("SORI_SKIP_T1_INTRADAY", raising=False)
    monkeypatch.setattr(toss_api, "is_configured", lambda: False)
    monkeypatch.setattr(kiwoom_api, "_call_all", candles)

    result = bt._get_t1_intraday_window("005500", date(2026, 11, 5), market_tag="[NXT]")

    assert calls == [("ka10080", {"stk_cd": "005500_AL", "tic_scope": "1",
                                 "upd_stkpc_tp": "0", "base_dt": "20261105"})]
    assert result["start_price"] == 20650


def test_eval_t1_prices_stores_actual_first_candle_open(monkeypatch):
    rec = type(
        "Rec",
        (),
        {"entry_price": 100.0, "stock_code": "005930", "trading_hours_json": None},
    )()
    monkeypatch.setattr(
        bt,
        "_get_t1_intraday_window",
        lambda *args, **kwargs: {
            "start_price": 98.0,
            "window_high": 105.0,
            "window_low": 97.0,
            "window_close": 102.0,
            "sell_window_high": 104.0,
            "sell_high_hh": 9,
            "sell_high_mm": 3,
            "eval_window": "09:00~09:10",
            "source_note": "test",
        },
    )

    out = bt._eval_t1_prices_for_rec(rec, date(2026, 1, 5), "2026-01-02")

    assert out["day_open"] == 98.0
    assert out["t1_open_return"] == -2.0
    assert out["mark_price"] == 104.0


def test_clean_learning_report_removes_markdown_table_and_liquidation_word():
    raw = """**1. 승패 원인 분석**
| 종목 | 결과 | 상세 |
|------|------|------|
| 삼화전기 | 청산 | -5% 터치 후 장초반 수익 |

## 핵심 교훈
청산으로 보지 말고 리스크로 본다."""

    out = bt._clean_learning_report_text(raw)
    assert "|------|" not in out
    assert "**" not in out
    assert "##" not in out
    assert "청산" not in out
    assert "- 삼화전기:" in out
    assert "-5% 터치" in out


def test_clean_learning_report_fixes_flow_unit_wording():
    out = bt._clean_learning_report_text("외국인 매도 27,000 원, 기관 매수 6,000 원")
    assert "27,000주" in out
    assert "6,000주" in out
    assert " 원" not in out


def test_feedback_detail_report_counts_actual_outcomes_not_reference_highs():
    text = bt.build_feedback_detail_report(
        [
            {
                "code": "000001",
                "name": "손절종목",
                "market_tag": "[KRX]",
                "bucket": "risk",
                "theme": "테마",
                "entry": 10000,
                "t1_marks": 10600,
                "t1_high": 10600,
                "t1_low": 9400,
                "t1_close": 9500,
                "return_pct": None,
                "potential_return_pct": 6.0,
                "actual_return_pct": None,
                "outcome": "패",
                "max_pct": 6.0,
                "min_pct": -6.0,
                "hit_target1": 1,
                "hit_target2": 1,
                "hit_stop": 1,
                "screen_score": 80,
                "rsi": 60,
                "volume_ratio": 2.0,
                "catchup_gap": 1.2,
                "inv_foreign": 0,
                "inv_inst": 0,
                "inv_indiv": 0,
                "stock_diff": 5.0,
                "risk_warnings": [],
                "discipline_summary": "",
            },
            {
                "code": "000002",
                "name": "익절종목",
                "market_tag": "[KRX]",
                "bucket": "risk",
                "theme": "테마",
                "entry": 10000,
                "t1_marks": 10400,
                "t1_high": 10400,
                "t1_low": 9900,
                "t1_close": 10100,
                "return_pct": 1.5,
                "potential_return_pct": 4.0,
                "actual_return_pct": 1.5,
                "outcome": "승",
                "max_pct": 4.0,
                "min_pct": -1.0,
                "hit_target1": 1,
                "hit_target2": 0,
                "hit_stop": 0,
                "screen_score": 70,
                "rsi": 55,
                "volume_ratio": 1.8,
                "catchup_gap": 1.0,
                "inv_foreign": 0,
                "inv_inst": 0,
                "inv_indiv": 0,
                "stock_diff": 3.0,
                "risk_warnings": [],
                "discipline_summary": "",
            },
        ]
    )

    assert "승 1건 | 패 1건" in text
    assert "위험: 1승/1패" in text
    assert "실제 수익률 보류 | 판정 패 | 참고 고가수익률 +6.00%" in text
    assert "승 2건" not in text


def test_learning_report_prompt_uses_actual_trade_outcomes(monkeypatch):
    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()

    captured = {}

    def fake_call_ai(system, prompt, max_tokens=0, **_kwargs):
        captured["prompt"] = prompt
        from utils.ai_client import AIResult

        return AIResult("핵심 교훈: 실제 매도 기준으로만 승패를 본다.")

    monkeypatch.setattr("utils.ai_client.call_ai_with_status", fake_call_ai)

    base = {
        "rec_date": "2026-06-30",
        "code": "000001",
        "market_tag": "[KRX]",
        "name": "테스트",
        "theme": "테마",
        "bucket": "risk",
        "entry": 10000,
        "t1_marks": 10600,
        "t1_marks_hhmm": "09:01",
        "t1_high": 10600,
        "t1_low": 9400,
        "max_pct": 6.0,
        "min_pct": -6.0,
        "screen_score": 70,
        "rsi": 60,
        "volume_ratio": 2.0,
        "catchup_gap": 1.0,
        "inv_foreign": 0,
        "inv_inst": 0,
        "inv_indiv": 0,
        "risk_warnings": [],
        "stock_diff": 5.0,
        "discipline_summary": "",
        "hit_target1": 1,
        "hit_target2": 1,
    }
    rows = [
        {**base, "name": "손절종목", "outcome": "패", "return_pct": None, "potential_return_pct": 6.0, "actual_return_pct": None, "hit_stop": 1},
        {**base, "name": "익절종목", "outcome": "승", "return_pct": 1.9, "potential_return_pct": 6.0, "actual_return_pct": 1.9, "hit_stop": 0},
        {**base, "name": "미매도종목", "outcome": "패", "return_pct": None, "potential_return_pct": 5.0, "actual_return_pct": None, "hit_stop": 1},
    ]

    report = bt.generate_learning_report(rows)

    assert report
    prompt = captured["prompt"]
    assert "실제 매매 복기 결과" in prompt
    assert "전체 3건 | 승 1 | 패 2 | 보류 0" in prompt
    assert "승 3" not in prompt
    assert "참고 고가" in prompt


def test_get_outcome_stats_by_rec_date_range_substr_datetime_rec_date(monkeypatch):
    """rec_date에 시각이 붙어도 앞 10자로 구간에 포함된다."""
    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()

    sess = bt.SessionLocal()
    sess.add(
        _make_rec(
            rec_date="2026-03-10T15:30:00",
            t1_return_pct=0.1,
            t1_hit_stop=0,
        )
    )
    sess.commit()
    sess.close()

    out = bt.get_outcome_stats_by_rec_date_range("2026-03-01", "2026-03-31")
    assert out["total"] == 1
    assert out["wins"] == 0
    assert out["losses"] == 1  # 가격 +0.1%라도 비용을 빼면 손실


def test_report_uses_mark_price_when_stored_return_is_missing(monkeypatch):
    """고가는 있는데 수익률 저장값이 비어도 +0.0% 패로 표시하면 안 된다."""
    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()

    sess = bt.SessionLocal()
    sess.add(
        _make_rec(
            rec_date="2026-06-12",
            stock_code="005290",
            stock_name="동진쎄미켐",
            evaluated=1,
            entry_price=58700,
            t1_marks_price=64000,
            t1_marks_hhmm="08:01",
            t1_return_pct=None,
            t1_hit_stop=0,
            trading_hours_json='{"nxt": true}',
        )
    )
    sess.commit()
    sess.close()

    report = bt.get_report_for_period(
        date(2026, 6, 12),
        date(2026, 6, 12),
        as_of=datetime(2026, 6, 16, 10, 30),
    )

    assert "승 1 | 패 0" in report
    assert "동진쎄미켐 | 진입가 58,700→64,000 (+8.8%) [승]" in report
    assert "(+0.0%) [패]" not in report


def test_actual_trade_report_uses_buy_sell_prices(monkeypatch):
    """실매매 report는 평가고가가 아니라 실제 매수/매도가로 승패를 낸다."""
    from stock import trade_review

    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()
    monkeypatch.setattr(
        bt,
        "_json_recommendation_keys_in_period",
        lambda since_date, until_date: {("2026-06-12", "000001")},
    )

    sess = bt.SessionLocal()
    sess.add(
        _make_rec(
            rec_date="2026-06-12",
            stock_code="000001",
            stock_name="테스트",
            bucket="main",
            evaluated=1,
            entry_price=10000,
            t1_marks_price=12000,
            t1_return_pct=20.0,
            trading_hours_json='{"nxt": true}',
        )
    )
    sess.commit()
    sess.close()

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 11000,
            "executed_at": "2026-06-12T19:00:00+09:00",
        },
    )
    monkeypatch.setattr(
        trade_review,
        "get_sell_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10500,
            "executed_at": "2026-06-15T08:01:00+09:00",
        },
    )

    report = bt.get_report_for_period(
        date(2026, 6, 12),
        date(2026, 6, 12),
        as_of=datetime(2026, 6, 16, 10, 30),
        actual_trades=True,
    )

    assert "전체 추천: 1종목" in report
    assert "승: 0종목" in report
    assert "패: 1종목" in report
    assert "보류: 0종목" in report
    assert "매수 11,000원 → 매도 10,500원" in report
    assert "수익률 -4.8% / 패" in report
    assert "평가고가" not in report
    assert "(+20.0%) [승]" not in report


def test_actual_trade_report_holds_missing_sell(monkeypatch):
    from stock import trade_review

    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()
    monkeypatch.setattr(
        bt,
        "_json_recommendation_keys_in_period",
        lambda since_date, until_date: {("2026-06-12", "000001")},
    )

    sess = bt.SessionLocal()
    sess.add(
        _make_rec(
            rec_date="2026-06-12",
            stock_code="000001",
            stock_name="테스트",
            evaluated=1,
            entry_price=10000,
            t1_marks_price=12000,
            t1_return_pct=20.0,
        )
    )
    sess.commit()
    sess.close()

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 11000,
            "executed_at": "2026-06-12T19:00:00+09:00",
        },
    )
    monkeypatch.setattr(trade_review, "get_sell_execution_for_recommendation", lambda rec_date, code: None)

    report = bt.get_report_for_period(
        date(2026, 6, 12),
        date(2026, 6, 12),
        as_of=datetime(2026, 6, 16, 10, 30),
        actual_trades=True,
    )

    assert "전체 추천: 1종목" in report
    assert "승: 0종목" in report
    assert "패: 0종목" in report
    assert "보류: 1종목" in report
    assert "매수 11,000원 / 매도 미확인" in report
    assert "보류 사유: 매도 미확인" in report


def test_actual_trade_report_counts_delivered_unevaluated_recommendation(monkeypatch):
    """금요일 추천도 T+1 평가 전이라 빠지지 않고 미매매 보류로 센다."""
    from stock import trade_review

    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()
    monkeypatch.setattr(
        bt,
        "_json_recommendation_keys_in_period",
        lambda since_date, until_date: {("2026-08-28", "000001")},
    )
    monkeypatch.setattr(trade_review, "get_execution_rows_for_recommendation", lambda *args: [])
    monkeypatch.setattr(trade_review, "get_buy_execution_for_recommendation", lambda *args: None)
    monkeypatch.setattr(trade_review, "get_sell_execution_for_recommendation", lambda *args: None)

    sess = bt.SessionLocal()
    sess.add_all(
        [
            _make_rec(
                rec_date="2026-08-28",
                stock_code="000001",
                stock_name="실제발송",
                evaluated=0,
                entry_price=10000,
            ),
            _make_rec(
                rec_date="2026-08-28",
                stock_code="000002",
                stock_name="발송실패",
                evaluated=1,
                entry_price=20000,
            ),
        ]
    )
    sess.commit()
    sess.close()

    report = bt.get_report_for_period(
        date(2026, 8, 24),
        date(2026, 8, 28),
        as_of=datetime(2026, 8, 28, 21, 0),
        title="📆 [주간 보고] 2026년 8월 4째주",
        actual_trades=True,
    )

    assert "전체 추천: 1종목" in report
    assert "보류: 1종목" in report
    assert "실제발송" in report
    assert "발송실패" not in report


def test_reprice_until_rec_date_iso_filters(monkeypatch):
    """until_rec_date_iso 가 있으면 그 이후 rec_date는 재채점 대상에서 제외된다."""
    calls = []

    def fake_eval(rec, ed, target):
        calls.append((rec.stock_code, str(rec.rec_date)[:10]))
        return None

    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()

    sess = bt.SessionLocal()
    sess.add_all(
        [
            _make_rec(rec_date="2026-01-10", stock_code="111111", evaluated=1),
            _make_rec(rec_date="2026-02-20", stock_code="222222", evaluated=1),
        ]
    )
    sess.commit()
    sess.close()

    monkeypatch.setattr(bt, "_eval_t1_prices_for_rec", fake_eval)
    n = bt.reprice_evaluated_recommendations(
        since_rec_date_iso="2026-01-01",
        until_rec_date_iso="2026-01-31",
    )
    assert n == 0
    assert len(calls) == 1
    assert calls[0][0] == "111111"


def test_reprice_stores_theoretical_window_return(monkeypatch):
    """재가격은 실제 매매 수익률이 아니라 평가구간 고가 기준 수익률을 저장한다."""
    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()

    sess = bt.SessionLocal()
    sess.add(
        _make_rec(
            rec_date="2026-06-12",
            stock_code="005290",
            evaluated=1,
            entry_price=58700,
            t1_return_pct=-3.0,
        )
    )
    sess.commit()
    sess.close()

    monkeypatch.setattr(
        bt,
        "_eval_t1_prices_for_rec",
        lambda rec, ed, target: {
            "day_open": 58700,
            "t1_high": 64000,
            "t1_low": 58000,
            "t1_close": 60700,
            "mark_price": 64000,
            "mark_method": "nxt_early_window_high_08_10",
            "mh": 8,
            "mmc": 1,
            "t1_return": 9.03,
            "t1_max": 9.03,
            "hit_t1": 1,
            "hit_t2": 1,
            "hit_stop": 0,
            "eval_window": "08:00~08:10",
            "window_volume": 1,
            "sell_window_volume": 1,
        },
    )

    assert bt.reprice_evaluated_recommendations(rec_date_eq="2026-06-12") == 1

    sess = bt.SessionLocal()
    rec = sess.query(bt.Recommendation).filter(bt.Recommendation.stock_code == "005290").one()
    try:
        assert rec.t1_return_pct == 9.03
        assert rec.t1_marks_price == 64000
    finally:
        sess.close()


def test_reprice_keeps_existing_intraday_mark_when_refresh_is_empty(monkeypatch):
    """일시적 빈 분봉 응답이 기존 정상 고가를 null로 덮어쓰면 안 된다."""
    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()

    sess = bt.SessionLocal()
    sess.add(
        _make_rec(
            rec_date="2026-06-12",
            stock_code="005290",
            evaluated=1,
            t1_marks_price=64000,
            t1_marks_hhmm="08:01",
            t1_marks_method="nxt_early_window_high_08_10",
            t1_eval_window="08:00~08:10",
        )
    )
    sess.commit()
    sess.close()

    monkeypatch.setattr(
        bt,
        "_eval_t1_prices_for_rec",
        lambda rec, ed, target: {
            "window_missing": True,
            "mark_price": None,
        },
    )

    n = bt.reprice_evaluated_recommendations(
        since_rec_date_iso="2026-06-01",
        until_rec_date_iso="2026-06-30",
    )

    sess = bt.SessionLocal()
    rec = sess.query(bt.Recommendation).filter(bt.Recommendation.stock_code == "005290").one()
    try:
        assert n == 0
        assert rec.t1_marks_price == 64000
        assert rec.t1_marks_hhmm == "08:01"
        assert rec.t1_marks_method == "nxt_early_window_high_08_10"
    finally:
        sess.close()


def test_feedback_detail_report_escapes_dynamic_html():
    text = bt.build_feedback_detail_report(
        [
            {
                "code": "000001",
                "name": "A<B전자",
                "market_tag": "[KRX]",
                "bucket": "main",
                "theme": "테마<강세>",
                "entry": 10000,
                "t1_marks": 10300,
                "t1_high": 10600,
                "t1_low": 9900,
                "t1_close": 10100,
                "return_pct": 3.0,
                "max_pct": 6.0,
                "min_pct": -1.0,
                "hit_target1": 1,
                "hit_target2": 1,
                "hit_stop": 0,
                "screen_score": 80,
                "rsi": 60,
                "volume_ratio": 2.0,
                "catchup_gap": 1.2,
                "inv_foreign": 0,
                "inv_inst": 0,
                "inv_indiv": 0,
                "stock_diff": 5.0,
                "risk_warnings": ["확인 <필요>"],
                "discipline_summary": "한 줄 <판단>",
            }
        ]
    )

    assert "A&lt;B전자" in text
    assert "테마&lt;강세&gt;" in text
    assert "확인 &lt;필요&gt;" in text
    assert "한 줄 &lt;판단&gt;" in text
    assert "score=80" in text
    assert "RSI=60" in text
    assert "거래량배율=2x" in text


def test_record_recommendation_preserves_missing_screener_metrics(monkeypatch):
    engine = __import__("sqlalchemy").create_engine("sqlite:///:memory:")
    monkeypatch.setattr(bt, "_get_engine", lambda: engine)
    monkeypatch.setattr(bt, "SessionLocal", sessionmaker(bind=engine))
    bt.Base.metadata.create_all(engine)
    bt._ensure_tables()

    ok = bt.record_recommendation(
        {
            "stock_code": "000001",
            "name": "테스트",
            "current_price": 10000,
            "bucket": "main",
        },
        rec_date="2026-05-26",
    )
    assert ok is True

    sess = bt.SessionLocal()
    rec = sess.query(bt.Recommendation).one()
    sess.close()

    assert rec.screen_score is None
    assert rec.rsi is None
    assert rec.volume_ratio is None
    assert rec.catchup_gap is None


def test_feedback_detail_report_marks_all_zero_screener_metrics_as_missing():
    text = bt.build_feedback_detail_report(
        [
            {
                "code": "000001",
                "name": "복구종목",
                "market_tag": "[KRX]",
                "bucket": "main",
                "theme": "테마",
                "entry": 10000,
                "t1_marks": 10300,
                "t1_high": 10400,
                "t1_low": 9700,
                "t1_close": 9900,
                "return_pct": 3.0,
                "max_pct": 4.0,
                "min_pct": -3.0,
                "hit_target1": 1,
                "hit_target2": 0,
                "hit_stop": 0,
                "screen_score": 0.0,
                "rsi": 0.0,
                "volume_ratio": 0.0,
                "catchup_gap": 0.0,
                "inv_foreign": 0,
                "inv_inst": 0,
                "inv_indiv": 0,
                "stock_diff": 0.0,
                "risk_warnings": [],
                "discipline_summary": "",
            }
        ]
    )

    assert "원본 지표 미기록" in text
    assert "score=0.0" not in text
    assert "RSI=0.0" not in text


def test_chart_review_uses_saved_volume_and_natural_particle():
    lines = bt._chart_review_lines(
        {
            "market_tag": "[KRX]",
            "eval_window": "09:00~09:10",
            "t1_marks": 2975,
            "t1_marks_hhmm": "09:01",
            "t1_close": 2885,
            "sell_window_volume": 406179,
            "window_volume": 1234567,
            "actual_sell_price": 2955,
            "high_miss_pct": 0.67,
        }
    )

    assert "평가구간 거래량은 406,179주" in lines[2]
    assert "토스 분봉 거래량이 없어" not in "\n".join(lines)
    assert "2,955원으로 고가 대비" in lines[3]


def test_feedback_summary_includes_candidate_flow_from_filter_audit(monkeypatch, tmp_path):
    audit_path = tmp_path / "filter_audit.json"
    audit_path.write_text(
        json.dumps(
            {
                "2026-06-11": {
                    "audit": {
                        "selected_counts": {"main": 1, "risk": 2, "total": 3},
                        "samples": {
                            "selected_main": ["동우팜투테이블"],
                            "selected_risk": ["하림", "원익홀딩스"],
                        },
                        "delivery": {
                            "candidate_count": 3,
                            "delivered_main": 1,
                            "delivered_risk": 2,
                            "selected_total": 3,
                        },
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(bt, "_FILTER_AUDIT_PATH", audit_path)

    text = bt.build_feedback_summary_report(
        [
            {
                "rec_date": "2026-06-11",
                "name": "하림",
                "bucket": "risk",
                "actual_buy_price": 2870,
                "actual_buy_qty": 500,
                "outcome": "승",
                "actual_return_pct": 2.96,
            },
            {
                "rec_date": "2026-06-11",
                "name": "원익홀딩스",
                "bucket": "risk",
                "actual_buy_price": 29000,
                "actual_buy_qty": 20,
                "outcome": "승",
                "actual_return_pct": 2.74,
            },
            {
                "rec_date": "2026-06-11",
                "name": "동우팜투테이블",
                "bucket": "main",
                "actual_buy_price": 2345,
                "actual_buy_qty": 400,
                "outcome": "승",
                "actual_return_pct": 1.2,
            },
        ]
    )

    assert "승 3 / 패 0 / 보류 0" in text
    assert "시드 분배(실제매수가×매수수량):\n- 메인" in text
    assert "메인 0원 (0.0%) / 위험" not in text
    assert "위험 2,015,000원 (68.2%)" in text


def test_feedback_actual_return_uses_official_buy_price(monkeypatch):
    from stock import trade_review

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 11000,
            "executed_at": "2026-06-12T19:00:00+09:00",
        },
    )
    monkeypatch.setattr(
        trade_review,
        "get_sell_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10500,
            "executed_at": "2026-06-15T08:01:00+09:00",
        },
    )

    out = bt._attach_sell_execution_to_feedback(
        {
            "rec_date": "2026-06-12",
            "code": "000001",
            "entry": 10000,
            "t1_marks": 10600,
            "return_pct": 6.0,
        }
    )

    assert out["actual_buy_price"] == 11000
    assert out["actual_sell_price"] == 10500
    assert out["actual_return_pct"] == -4.76
    assert out["actual_return_pct"] == out["actual_net_return_pct"]
    assert out["outcome"] == "패"
    assert out["buy_vs_recommend_pct"] == 10.0


def test_feedback_estimates_domestic_sell_tax_when_toss_returns_zero(monkeypatch):
    from stock import trade_review

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 672,
            "price": 50643,
            "fee": 0,
            "tax": 0,
            "executed_at": "2026-07-02T09:06:00+09:00",
        },
    )
    monkeypatch.setattr(
        trade_review,
        "get_sell_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 672,
            "price": 50703,
            "fee": 0,
            "tax": 0,
            "executed_at": "2026-07-02T09:07:00+09:00",
        },
    )

    out = bt._attach_sell_execution_to_feedback(
        {
            "rec_date": "2026-07-01",
            "code": "028050",
            "entry": 51500,
            "t1_marks": 51300,
            "return_pct": -0.39,
        }
    )

    assert out["actual_gross_return_pct"] == 0.12
    assert out["actual_sell_tax"] == 68144.0
    assert out["actual_sell_tax_estimated"] is True
    assert out["actual_return_pct"] == -0.11
    assert out["actual_net_return_pct"] == -0.11
    assert out["actual_net_profit_amount"] == -38038.0
    assert out["outcome"] == "패"


def test_feedback_actual_return_uses_net_proceeds_after_fee_and_tax(monkeypatch):
    from stock import trade_review

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 672,
            "price": 50643,
            "fee": 0,
            "tax": 0,
            "executed_at": "2026-07-02T09:06:00+09:00",
        },
    )
    monkeypatch.setattr(
        trade_review,
        "get_sell_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 672,
            "price": 50703,
            "fee": 0,
            "tax": 51109,
            "executed_at": "2026-07-02T09:07:00+09:00",
        },
    )

    out = bt._attach_sell_execution_to_feedback(
        {
            "rec_date": "2026-07-01",
            "code": "028050",
            "entry": 51500,
            "t1_marks": 51300,
            "return_pct": -0.39,
        }
    )

    assert out["actual_gross_return_pct"] == 0.12
    assert out["actual_return_pct"] == -0.06
    assert out["actual_net_return_pct"] == -0.06
    assert out["actual_net_profit_amount"] == -21003.0
    assert out["actual_sell_proceeds_amount"] == 34016197.0
    assert out["outcome"] == "패"


def test_feedback_matches_overnight_lot_instead_of_averaging_all_toss_orders(monkeypatch, tmp_path):
    from stock import trade_review

    engine = __import__("sqlalchemy").create_engine(f"sqlite:///{tmp_path / 'trade_review.db'}")
    local_session = sessionmaker(bind=engine)
    monkeypatch.setattr(trade_review, "_get_engine", lambda: engine)
    monkeypatch.setattr(trade_review, "SessionLocal", local_session)
    trade_review.Base.metadata.create_all(engine)

    rows = [
        ("BUY", 149, 51300, "2026-07-01T15:12:39+09:00", "buy-a"),
        ("SELL", 149, 51500, "2026-07-01T15:19:46+09:00", "sell-a"),
        ("BUY", 124, 51600, "2026-07-01T15:19:50+09:00", "buy-b"),
        ("SELL", 124, 50400, "2026-07-02T09:00:26+09:00", "sell-b"),
        ("BUY", 399, 50100, "2026-07-02T09:06:21+09:00", "buy-c"),
        ("SELL", 399, 50500, "2026-07-02T09:07:39+09:00", "sell-c"),
    ]
    for side, qty, price, executed_at, order_id in rows:
        trade_review.record_execution(
            {
                "rec_date": "2026-07-01",
                "order_id": order_id,
                "source": "toss_order_detail",
                "trace_status": "FILLED",
                "code": "028050",
                "name": "삼성E&A",
                "side": side,
                "qty": qty,
                "price": price,
                "fee": 0,
                "tax": 0,
                "executed_at": executed_at,
            }
        )

    out = bt._attach_sell_execution_to_feedback(
        {
            "rec_date": "2026-07-01",
            "eval_date": "2026-07-02",
            "code": "028050",
            "entry": 51500,
            "t1_marks": 51300,
            "return_pct": -0.39,
        }
    )

    assert out["actual_buy_price"] == 51600
    assert out["actual_buy_qty"] == 124
    assert out["actual_sell_price"] == 50400
    assert out["actual_sell_qty"] == 124
    assert out["actual_sell_at"] == "2026-07-02T09:00:26+09:00"
    assert out["actual_return_pct"] == -2.55
    assert out["outcome"] == "패"


def test_overnight_pair_combines_every_partial_sell_until_original_buy_is_closed():
    rows = [
        {"id": 1, "side": "BUY", "qty": 10, "price": 10000, "fee": 0, "tax": 0, "executed_at": "2026-07-01T15:10:00+09:00"},
        {"id": 2, "side": "SELL", "qty": 4, "price": 10100, "fee": 0, "tax": 0, "executed_at": "2026-07-02T09:00:00+09:00"},
        {"id": 3, "side": "SELL", "qty": 6, "price": 10200, "fee": 0, "tax": 0, "executed_at": "2026-07-02T09:01:00+09:00"},
        {"id": 4, "side": "BUY", "qty": 5, "price": 9900, "fee": 0, "tax": 0, "executed_at": "2026-07-02T09:02:00+09:00"},
        {"id": 5, "side": "SELL", "qty": 5, "price": 10300, "fee": 0, "tax": 0, "executed_at": "2026-07-02T09:03:00+09:00"},
    ]

    buy, sell = bt._match_overnight_execution_pair(rows, "2026-07-01", "2026-07-02")

    assert buy["qty"] == 10
    assert sell["qty"] == 10
    assert sell["price"] == 10160.0
    assert len(sell["fills"]) == 2


def test_feedback_marks_loss_when_stop_touched_before_actual_sell(monkeypatch):
    from stock import trade_review

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10000,
            "executed_at": "2026-06-12T19:00:00+09:00",
        },
    )
    monkeypatch.setattr(
        trade_review,
        "get_sell_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10200,
            "executed_at": "2026-06-15T08:10:00+09:00",
        },
    )

    out = bt._attach_sell_execution_to_feedback(
        {
            "rec_date": "2026-06-12",
            "eval_date": "2026-06-15",
            "code": "000001",
            "entry": 10000,
            "t1_marks": 10600,
            "return_pct": 6.0,
            "hit_stop": 1,
            "low_hh": 8,
            "low_mm": 5,
        }
    )

    assert out["actual_return_pct"] == 1.77
    assert out["stop_touched_before_sell"] is True
    assert out["outcome"] == "패"


def test_feedback_keeps_win_when_actual_sell_precedes_stop_touch(monkeypatch):
    from stock import trade_review

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10000,
            "executed_at": "2026-06-12T19:00:00+09:00",
        },
    )
    monkeypatch.setattr(
        trade_review,
        "get_sell_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10200,
            "executed_at": "2026-06-15T08:01:00+09:00",
        },
    )

    out = bt._attach_sell_execution_to_feedback(
        {
            "rec_date": "2026-06-12",
            "eval_date": "2026-06-15",
            "code": "000001",
            "entry": 10000,
            "t1_marks": 10600,
            "return_pct": 6.0,
            "hit_stop": 1,
            "low_hh": 8,
            "low_mm": 5,
        }
    )

    assert out["actual_return_pct"] == 1.77
    assert out["stop_touched_before_sell"] is False
    assert out["outcome"] == "승"


def test_feedback_marks_loss_when_stop_touched_without_sell(monkeypatch):
    from stock import trade_review

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10000,
            "executed_at": "2026-06-12T19:00:00+09:00",
        },
    )
    monkeypatch.setattr(trade_review, "get_sell_execution_for_recommendation", lambda rec_date, code: None)

    out = bt._attach_sell_execution_to_feedback(
        {
            "rec_date": "2026-06-12",
            "eval_date": "2026-06-15",
            "code": "000001",
            "entry": 10000,
            "t1_marks": 10600,
            "return_pct": 6.0,
            "hit_stop": 1,
            "t1_low_hhmm": "08:05",
        }
    )

    assert out["actual_sell_price"] is None
    assert out["return_pct"] is None
    assert out["stop_touched_before_sell"] is True
    assert out["outcome"] == "패"
    assert out["sell_status"] == "매도 전 -5% 터치 / 실제 매도 미확인"


def test_feedback_ignores_sell_before_latest_buy(monkeypatch):
    from stock import trade_review

    monkeypatch.setattr(
        trade_review,
        "get_buy_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10000,
            "executed_at": "2026-06-12T19:25:40+09:00",
        },
    )
    monkeypatch.setattr(
        trade_review,
        "get_sell_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10200,
            "executed_at": "2026-06-12T19:25:00+09:00",
        },
    )

    out = bt._attach_sell_execution_to_feedback(
        {"rec_date": "2026-06-12", "code": "000001", "entry": 10000, "t1_marks": 10600}
    )

    assert out["actual_buy_price"] == 10000
    assert out["actual_sell_price"] is None
    assert out["outcome"] == "보류"
    assert out["sell_status"] == "매도 미확인 / 채점 보류"


def test_feedback_with_sell_but_missing_buy_is_held_for_manual_check(monkeypatch):
    from stock import trade_review

    monkeypatch.setattr(trade_review, "get_buy_execution_for_recommendation", lambda rec_date, code: None)
    monkeypatch.setattr(
        trade_review,
        "get_sell_execution_for_recommendation",
        lambda rec_date, code: {
            "source": "toss_order_detail",
            "qty": 10,
            "price": 10500,
            "executed_at": "2026-06-15T08:01:00+09:00",
        },
    )

    out = bt._attach_sell_execution_to_feedback(
        {"rec_date": "2026-06-12", "code": "000001", "entry": 10000, "t1_marks": 10600}
    )

    assert out["actual_return_pct"] is None
    assert out["outcome"] == "보류"
    assert out["sell_status"] == "매수 미확인 / 채점 보류"
