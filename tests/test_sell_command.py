import asyncio
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from telegram_bot import bot


class _Message:
    def __init__(self):
        self.date = datetime(2026, 8, 26, 9, 30, tzinfo=ZoneInfo("Asia/Seoul"))
        self.replies = []

    async def reply_text(self, text, **_kwargs):
        self.replies.append(text)


def _update():
    return SimpleNamespace(message=_Message())


def test_sell_list_refreshes_toss_once_before_showing_candidates(monkeypatch):
    import stock.backtest as backtest
    import stock.toss_order_tracker as tracker

    calls = []
    update = _update()

    async def allow(*_args):
        return True

    monkeypatch.setattr(bot, "_check_command_cooldown", allow)
    monkeypatch.setattr(backtest, "previous_market_day", lambda _day: datetime(2026, 8, 25).date())
    monkeypatch.setattr(
        tracker,
        "sync_toss_executions_for_rec_date",
        lambda rec_date, trade_date=None: calls.append((rec_date, trade_date)) or {"changed": 0},
    )
    monkeypatch.setattr(
        tracker,
        "get_manual_sell_candidates",
        lambda _day: [{"code": "005930", "name": "삼성전자"}],
    )

    asyncio.run(bot.sell_command(update, SimpleNamespace(args=[])))

    assert calls == [("2026-08-25", datetime(2026, 8, 26).date())]
    assert "삼성전자" in update.message.replies[0]


def test_sell_list_stops_when_toss_refresh_fails(monkeypatch):
    import stock.backtest as backtest
    import stock.toss_order_tracker as tracker

    update = _update()

    async def allow(*_args):
        return True

    monkeypatch.setattr(bot, "_check_command_cooldown", allow)
    monkeypatch.setattr(backtest, "previous_market_day", lambda _day: datetime(2026, 8, 25).date())
    monkeypatch.setattr(
        tracker,
        "sync_toss_executions_for_rec_date",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(tracker.TossExecutionSyncError("timeout")),
    )
    monkeypatch.setattr(
        tracker,
        "get_manual_sell_candidates",
        lambda _day: (_ for _ in ()).throw(AssertionError("조회 실패를 매도 없음으로 바꾸면 안 됨")),
    )

    asyncio.run(bot.sell_command(update, SimpleNamespace(args=[])))

    assert len(update.message.replies) == 1
    assert "토스 실제 체결 조회에 실패" in update.message.replies[0]
