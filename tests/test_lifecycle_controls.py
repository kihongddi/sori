import asyncio
from pathlib import Path
from types import SimpleNamespace

import main as sori_main
from telegram_bot import bot


_PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _Message:
    def __init__(self):
        self.sent: list[str] = []

    async def reply_text(self, text: str, **_kwargs):
        self.sent.append(text)


def _update(chat_id: str):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        message=_Message(),
    )


def test_auto_start_keeps_existing_sori(monkeypatch, tmp_path):
    monkeypatch.setattr(sori_main, "_PID_FILE", tmp_path / ".sori.pid")
    monkeypatch.setattr(sori_main, "_find_sori_process_ids", lambda: [1234])
    monkeypatch.setattr(
        sori_main.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not kill")),
    )

    assert sori_main._prepare_single_instance(replace=False) is False
    assert not sori_main._PID_FILE.exists()


def test_relative_legacy_process_requires_matching_pid_file_time(monkeypatch, tmp_path):
    pid_file = tmp_path / ".sori.pid"
    pid_file.write_text("1234", encoding="utf-8")
    pid_mtime = pid_file.stat().st_mtime
    monkeypatch.setattr(sori_main, "_PID_FILE", pid_file)
    monkeypatch.setattr(sori_main.os, "name", "nt")
    monkeypatch.setattr(sori_main.os, "getpid", lambda: 9999)
    process_result = SimpleNamespace(
        returncode=0,
        stdout=f"1234|False|{pid_mtime}\n",
    )
    monkeypatch.setattr(sori_main.subprocess, "run", lambda *_args, **_kwargs: process_result)

    assert sori_main._find_sori_process_ids() == [1234]

    process_result.stdout = f"1234|False|{pid_mtime + 300}\n"
    assert sori_main._find_sori_process_ids() == []


def test_manual_start_replaces_verified_sori_and_writes_pid(monkeypatch, tmp_path):
    pid_file = tmp_path / ".sori.pid"
    calls = []
    monkeypatch.setattr(sori_main, "_PID_FILE", pid_file)
    monkeypatch.setattr(sori_main, "_find_sori_process_ids", lambda: [1234])
    monkeypatch.setattr(sori_main.os, "getpid", lambda: 9999)
    monkeypatch.setattr(
        sori_main.subprocess,
        "run",
        lambda command, **_kwargs: calls.append(command) or SimpleNamespace(returncode=0),
    )

    assert sori_main._prepare_single_instance(replace=True) is True
    assert calls == [["taskkill", "/F", "/PID", "1234"]]
    assert pid_file.read_text(encoding="utf-8") == "9999"


def test_manual_start_stops_when_existing_sori_cannot_be_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(sori_main, "_PID_FILE", tmp_path / ".sori.pid")
    monkeypatch.setattr(sori_main, "_find_sori_process_ids", lambda: [1234])
    monkeypatch.setattr(
        sori_main.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1),
    )

    assert sori_main._prepare_single_instance(replace=True) is False
    assert not sori_main._PID_FILE.exists()


def test_pid_cleanup_only_removes_current_process_file(monkeypatch, tmp_path):
    pid_file = tmp_path / ".sori.pid"
    monkeypatch.setattr(sori_main, "_PID_FILE", pid_file)
    monkeypatch.setattr(sori_main.os, "getpid", lambda: 9999)

    pid_file.write_text("1111", encoding="utf-8")
    sori_main._clear_own_pid_file()
    assert pid_file.exists()

    pid_file.write_text("9999", encoding="utf-8")
    sori_main._clear_own_pid_file()
    assert not pid_file.exists()


def test_config_error_does_not_replace_running_bot(monkeypatch):
    monkeypatch.setattr(sori_main.sys, "argv", ["main.py"])
    monkeypatch.setattr(sori_main, "_configure_console_encoding", lambda: None)
    monkeypatch.setattr(sori_main, "_setup_logging", lambda: None)
    monkeypatch.setattr(
        sori_main,
        "check_config",
        lambda: (_ for _ in ()).throw(ValueError("설정 오류")),
    )
    monkeypatch.setattr(
        sori_main,
        "_prepare_single_instance",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("must not replace")),
    )

    sori_main.main()


def test_stop_command_is_owner_only(monkeypatch):
    monkeypatch.setattr(bot, "TELEGRAM_CHAT_ID", "100")
    bot._COMMAND_LAST_RUN.clear()
    application = SimpleNamespace(stop_calls=0)
    application.stop_running = lambda: setattr(
        application, "stop_calls", application.stop_calls + 1
    )

    owner_update = _update("100")
    asyncio.run(
        bot.stop_command(owner_update, SimpleNamespace(application=application))
    )
    assert application.stop_calls == 1
    assert owner_update.message.sent == ["⏹️ 소리 봇을 종료합니다."]

    other_update = _update("200")
    asyncio.run(
        bot.stop_command(other_update, SimpleNamespace(application=application))
    )
    assert application.stop_calls == 1
    assert other_update.message.sent == ["⛔ 이 명령을 사용할 권한이 없습니다."]


def test_restart_command_is_owner_only_and_uses_absolute_main(monkeypatch):
    monkeypatch.setattr(bot, "TELEGRAM_CHAT_ID", "100")
    bot._COMMAND_LAST_RUN.clear()
    calls = []

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(bot.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(bot.os, "execv", lambda executable, args: calls.append((executable, args)))

    other_update = _update("200")
    asyncio.run(bot.restart_command(other_update, SimpleNamespace()))
    assert calls == []

    owner_update = _update("100")
    asyncio.run(bot.restart_command(owner_update, SimpleNamespace()))
    assert len(calls) == 1
    assert Path(calls[0][1][1]).is_absolute()
    assert Path(calls[0][1][1]).name == "main.py"


def test_windows_launchers_set_project_working_directory():
    vbs = (_PROJECT_ROOT / "start_sori.vbs").read_text(encoding="utf-8")
    setup = (_PROJECT_ROOT / "setup_windows_task.ps1").read_text(encoding="utf-8")

    assert "WshShell.CurrentDirectory = SoriRoot" in vbs
    assert "-WorkingDirectory $SoriRoot" in setup
