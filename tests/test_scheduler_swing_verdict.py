"""오버나이트 추천 메시지의 전송 간격과 표시 형식 검사."""

import asyncio

from scheduler.jobs import (
    _display_stock_code,
    _format_saved_swing_recommendations_summary,
    _market_tag,
)

import scheduler.jobs as scheduler


def test_send_swing_dm_with_gap_waits_before_next_build_start(monkeypatch):
    sent = []
    sleeps = []
    now = [100.0]

    async def fake_send(text, *, label):
        sent.append((text, label, now[0]))
        return True

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(scheduler, "_send_with_plain_fallback", fake_send)
    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler._time_module, "monotonic", lambda: now[0])

    state = {}
    assert asyncio.run(
        scheduler._send_swing_dm_with_gap("첫 DM", label="first", state=state, gap_sec=30)
    ) is True
    now[0] += 5
    assert asyncio.run(
        scheduler._send_swing_dm_with_gap("두번째 DM", label="second", state=state, gap_sec=30)
    ) is True

    assert sleeps == [25.0]
    assert sent == [("첫 DM", "first", 100.0), ("두번째 DM", "second", 130.0)]
    assert state["last_build_started_at"] == 130.0


def test_swing_dm_build_window_waits_remaining_time_before_send(monkeypatch):
    sleeps = []
    now = [200.0]

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler._time_module, "monotonic", lambda: now[0])

    started_at = now[0]
    now[0] += 7
    asyncio.run(
        scheduler._wait_until_swing_dm_build_window_elapsed(
            started_at,
            label="stock build",
            gap_sec=30,
        )
    )

    assert sleeps == [23.0]
    assert now[0] == 230.0


def test_resend_saved_swing_recommendations_uses_item_messages_with_shared_gap(monkeypatch):
    calls = []

    async def fake_send(text, *, label, state, **kwargs):
        calls.append((text, label, id(state)))
        state["last_build_started_at"] = float(len(calls))
        return True

    monkeypatch.setattr(
        scheduler,
        "_load_daily_recommendations",
        lambda: {
            "2026-07-07": {
                "items": [
                    {
                        "stock_code": "003230",
                        "name": "삼양식품",
                        "bucket": "main",
                        "current_price": 1220000,
                        "screen_score": 55.7,
                        "trading_value": 127618000000,
                        "volume_ratio20": 2.1,
                        "execution_strength": 3.2,
                    },
                    {
                        "stock_code": "004370",
                        "name": "농심",
                        "bucket": "risk",
                        "current_price": 364500,
                        "screen_score": 49.0,
                        "trading_value": 47000000000,
                        "volume_ratio20": 1.11,
                        "execution_strength": 14.9,
                    },
                ]
            }
        },
    )
    monkeypatch.setattr(scheduler, "_send_swing_dm_with_gap", fake_send)

    assert asyncio.run(scheduler.resend_saved_swing_recommendations("2026-07-07")) is True

    assert [label for _, label, _ in calls] == [
        "15:00 saved recommendation resend header",
        "15:00 saved recommendation resend 1",
        "15:00 saved recommendation resend 2",
    ]
    assert len({state_id for _, _, state_id in calls}) == 1
    assert "삼양식품" in calls[1][0]
    assert "농심" in calls[2][0]
    assert "시드 100%" not in calls[1][0]
    assert "시드 100%" not in calls[2][0]


def test_display_stock_code_strips_internal_suffix():
    assert _display_stock_code("009470_AL") == "009470"
    assert _display_stock_code("007810") == "007810"


def test_market_tag_overrides_stale_krx_payload_when_code_is_nxt(monkeypatch):
    import scheduler.jobs as scheduler

    monkeypatch.setattr(scheduler, "_is_nxt_code", lambda code: True)

    assert _market_tag(
        "대한항공",
        "003490_AL",
        {"trading_hours": {"nxt": False}, "market_tag": "[KRX]"},
    ) == "[NXT]"


def test_saved_swing_recommendation_summary_keeps_market_tag_names_and_escapes_html(monkeypatch):
    import scheduler.jobs as scheduler

    monkeypatch.setattr(scheduler, "_is_nxt_code", lambda code: True)
    text = _format_saved_swing_recommendations_summary(
        [
            {
                "stock_code": "006280_AL",
                "name": "녹십자<A>",
                "bucket": "main",
                "theme": "신약<개발>",
                "current_price": 150600,
                "screen_score": 39.2,
                "rsi": 63.96,
                "volume_ratio20": 4.2,
                "catchup_gap": -4.39,
                "stock_diff": 4.89,
                "inv_foreign": 6000,
                "inv_inst": 11000,
                "overnight_verdict": "종가 진입 적합",
                "entry_guidance": "한 줄 판단: 관심은 둘 수 있지만 확인 필요",
                "risk_warnings": ["확인 <필요>"],
            }
        ],
        rec_date_iso="2026-05-27",
    )

    assert "녹십자" in text
    assert "006280" in text
    assert "메인" in text
    assert "[NXT]" in text
    assert "신약&lt;개발&gt;" in text
    assert "확인 &lt;필요&gt;" in text
    assert "?" not in text


def test_plain_text_from_html_escapes_dynamic_text():
    from scheduler.jobs import _plain_text_from_html

    out = _plain_text_from_html("<b>제목</b> 종목<A> &amp; 분석")
    assert "<b>" not in out
    assert "&lt;A&gt;" not in out  # unknown tag is stripped as a Telegram tag candidate
    assert "분석" in out


def test_scan_etf_arbitrage_skips_insane_nav_rows(monkeypatch):
    """거래정지·단위 꼬임처럼 가격/NAV 비율이 비정상인 행은 스캔 결과에서 제외."""
    from stock import etf_nav

    fake_items = [
        {
            "stk_cd": "265690_AL",
            "stk_nm": "ACE_RU",
            "close_pric": "8535",
            "nav": "48",
            "trde_qty": "0",
            "trace_idex_nm": "MSCI",
        },
        {
            "stk_cd": "069500",
            "stk_nm": "KODEX 200",
            "close_pric": "10000",
            "nav": "9600",
            "trde_qty": "500000",
            "trace_idex_nm": "KOSPI200",
        },
    ]
    monkeypatch.setattr(etf_nav.kw, "is_configured", lambda: True)
    monkeypatch.setattr(etf_nav.kw, "_call_all", lambda *a, **k: fake_items)

    results = etf_nav.scan_etf_arbitrage()
    codes = [r["code"] for r in results]
    assert "265690_AL" not in codes
    assert "069500" in codes
