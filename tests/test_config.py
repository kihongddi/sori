import pytest

import config


def test_check_config_accepts_required_connection_settings(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "123456")
    monkeypatch.setattr(config, "SORI_BROKER", "toss")

    config.check_config()


def test_check_config_reports_all_missing_required_settings(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "")

    with pytest.raises(ValueError) as error:
        config.check_config()

    message = str(error.value)
    assert "TELEGRAM_BOT_TOKEN" in message
    assert "TELEGRAM_CHAT_ID" in message


def test_check_config_rejects_unknown_broker(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "123456")
    monkeypatch.setattr(config, "SORI_BROKER", "wrong-name")

    with pytest.raises(ValueError, match="toss 또는 kiwoom"):
        config.check_config()
