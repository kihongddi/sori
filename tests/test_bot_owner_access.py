"""실제 텔레그램 입력 분배기를 거치되, 통신과 명령 본문은 실행하지 않는다."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, ExtBot, TypeHandler
from telegram.request import BaseRequest

from telegram_bot import bot


class _OfflineRequest(BaseRequest):
    @property
    def read_timeout(self):
        return 5.0

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, **kwargs):
        assert url.endswith("/getMe"), "외부 전송이나 조회를 시도해서는 안 된다"
        return 200, json.dumps({
            "ok": True,
            "result": {"id": 999, "is_bot": True, "first_name": "SORI", "username": "sori_test_bot"},
        }).encode()


def _message(chat_id=100, user_id=100, text="/report", chat_type="private"):
    message = {
        "message_id": 1, "date": 1700000000,
        "chat": {"id": chat_id, "type": chat_type},
        "text": text,
    }
    if user_id is not None:
        message["from"] = {"id": user_id, "is_bot": False, "first_name": "Test"}
    if text.startswith("/"):
        message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text)}]
    return message


def _callback(chat_id=100, user_id=100):
    return {
        "id": "test-click", "chat_instance": "test-chat", "data": "test-button",
        "from": {"id": user_id, "is_bot": False, "first_name": "Test"},
        "message": _message(chat_id=chat_id, user_id=999, text="button"),
    }


def _dispatch(monkeypatch, payload, owner_id="100"):
    monkeypatch.setattr(bot, "TELEGRAM_CHAT_ID", owner_id)
    callbacks = {}
    for name in (
        "ping_command", "restart_command", "stop_command", "test_command",
        "report_command", "theme_command", "token_command", "help_command", "handle_message",
    ):
        callbacks[name] = AsyncMock()
        monkeypatch.setattr(bot, name, callbacks[name])

    async def run():
        telegram_bot = ExtBot(
            token="999:offline-test", request=_OfflineRequest(), get_updates_request=_OfflineRequest(),
        )
        app = Application.builder().bot(telegram_bot).job_queue(None).updater(None).build()
        bot._register_handlers(app)
        button = AsyncMock()
        remaining_groups = AsyncMock()
        errors = AsyncMock()
        app.add_handler(CallbackQueryHandler(button))
        app.add_handler(TypeHandler(Update, remaining_groups), group=1)
        app.add_error_handler(errors)
        async with app:
            await app.process_update(Update.de_json({"update_id": 1, **payload}, app.bot))
        errors.assert_not_awaited()
        return callbacks, button, remaining_groups

    return asyncio.run(run())


@pytest.mark.parametrize("command", ["ping", "restart", "stop", "test", "report", "theme", "token", "help"])
@pytest.mark.parametrize("is_owner", [True, False])
def test_registered_commands_check_owner_before_callback(monkeypatch, command, is_owner):
    identity = 100 if is_owner else 200
    callbacks, button, remaining = _dispatch(
        monkeypatch, {"message": _message(identity, identity, f"/{command}")},
    )
    assert callbacks[f"{command}_command"].await_count == int(is_owner)
    assert sum(callback.await_count for callback in callbacks.values()) == int(is_owner)
    assert remaining.await_count == int(is_owner)
    button.assert_not_awaited()


@pytest.mark.parametrize("text", ["삼성전자", "005930"])
@pytest.mark.parametrize("is_owner", [True, False])
def test_stock_input_checks_owner_before_analysis(monkeypatch, text, is_owner):
    identity = 100 if is_owner else 200
    callbacks, _, remaining = _dispatch(
        monkeypatch, {"message": _message(identity, identity, text)},
    )
    assert callbacks["handle_message"].await_count == int(is_owner)
    assert remaining.await_count == int(is_owner)


@pytest.mark.parametrize("chat_id,user_id,allowed", [(100, 100, True), (200, 200, False), (100, 200, False)])
def test_button_input_uses_clicking_user_not_message_author(monkeypatch, chat_id, user_id, allowed):
    callbacks, button, remaining = _dispatch(monkeypatch, {"callback_query": _callback(chat_id, user_id)})
    assert button.await_count == int(allowed)
    assert remaining.await_count == int(allowed)
    assert not any(callback.await_count for callback in callbacks.values())


@pytest.mark.parametrize("owner_id,payload", [
    ("", {"message": _message()}),
    (None, {"message": _message()}),
    ("not-an-id", {"message": _message()}),
    ("-100", {"message": _message(-100, 100, chat_type="group")}),
    ("100", {"message": _message(user_id=200)}),
    ("100", {"message": _message(user_id=None)}),
    ("100", {"message": _message(chat_type="supergroup")}),
    ("100", {"channel_post": _message(chat_type="channel", user_id=None)}),
    ("100", {"edited_message": _message(200, 200)}),
    ("100", {}),
])
def test_missing_or_non_private_identity_stops_all_processing(monkeypatch, owner_id, payload):
    callbacks, button, remaining = _dispatch(monkeypatch, payload, owner_id)
    assert not any(callback.await_count for callback in callbacks.values())
    button.assert_not_awaited()
    remaining.assert_not_awaited()


def test_whitespace_in_configured_owner_id_does_not_block_owner(monkeypatch):
    callbacks, _, remaining = _dispatch(monkeypatch, {"message": _message()}, " 100 ")
    callbacks["report_command"].assert_awaited_once()
    remaining.assert_awaited_once()
