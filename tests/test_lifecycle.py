from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from tg_contact_relay import main
from tg_contact_relay.config import Settings
from tg_contact_relay.process_lock import ProcessLock
from tg_contact_relay.storage import ConversationStore


def polling_settings(tmp_path):
    return replace(
        Settings(),
        database_path=str(tmp_path / "relay.sqlite3"),
        telegram_bot_token="test-token",
        telegram_admin_chat_id="-1001",
        telegram_admin_user_ids=(42,),
        telegram_polling_enabled=True,
        telegram_relay=True,
        web_contact_api=False,
    )


class StableRelay:
    instances = []

    def __init__(self, settings):
        ConversationStore(settings.database_path)
        self.stopped = False
        self.event = asyncio.Event()
        self.__class__.instances.append(self)

    async def validate_telegram(self):
        return None

    async def run(self, *, validated=False, locked=False):
        assert validated and locked
        self.diagnostics.progress('telegram', success=True, poll=True)
        await self.event.wait()

    async def stop(self):
        self.stopped = True
        self.event.set()


class OneShotRelay(StableRelay):
    async def run(self, *, validated=False, locked=False):
        return None


class BrokenRelay(StableRelay):
    async def validate_telegram(self):
        raise RuntimeError("telegram validation failed")


def test_polling_start_health_and_normal_shutdown(monkeypatch, tmp_path):
    StableRelay.instances.clear()
    monkeypatch.setattr(main, "TelegramRelay", StableRelay)
    app = main.create_app(polling_settings(tmp_path))
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "polling": "running"}
    assert StableRelay.instances[0].stopped is True


def test_unexpected_polling_completion_is_degraded(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "TelegramRelay", OneShotRelay)
    app = main.create_app(polling_settings(tmp_path))
    with TestClient(app) as client:
        time.sleep(0.02)
        response = client.get("/healthz")
        assert response.status_code == 503
        assert response.json()["status"] == "degraded"
        assert response.json()["polling"] in {"stopped", "failed"}


def test_polling_start_failure_aborts_startup_and_releases_resources(monkeypatch, tmp_path):
    BrokenRelay.instances.clear()
    monkeypatch.setattr(main, "TelegramRelay", BrokenRelay)
    settings = polling_settings(tmp_path)
    app = main.create_app(settings)
    with pytest.raises(RuntimeError, match="telegram validation failed"):
        with TestClient(app):
            pytest.fail("startup validation failure was swallowed")
    assert BrokenRelay.instances[0].stopped is True
    with ProcessLock(settings.database_path):
        pass


def test_process_lock_is_released_after_normal_shutdown(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "TelegramRelay", StableRelay)
    first = main.create_app(polling_settings(tmp_path))
    with TestClient(first) as client:
        assert client.get("/healthz").status_code == 200
    second = main.create_app(polling_settings(tmp_path))
    with TestClient(second) as client:
        assert client.get("/healthz").status_code == 200


# Exercise the real CLI, Uvicorn and TelegramRelay in a child process. Only the
# Telegram transport is fake; no bot token or network request is needed.
CLI_FAULT_INJECTION = r'''
import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import uvicorn
from aiogram.enums import ChatType

from tg_contact_relay import cli, main, relay
from tg_contact_relay.config import Settings
from tg_contact_relay.process_lock import ProcessLock

database, marker, mode, channel = sys.argv[1:]
server = None

class CapturedServer(uvicorn.Server):
    def __init__(self, config):
        global server
        super().__init__(config)
        server = self

uvicorn.Server = CapturedServer

class FakeTransport:
    def __init__(self):
        self.session = SimpleNamespace(close=self.close)
        self.owner = None

    async def close(self):
        with Path(marker).open("a", encoding="utf-8") as output:
            output.write("transport-closed\n")

    async def get_chat(self, *args):
        if mode == "startup":
            raise RuntimeError("injected startup failure")
        return SimpleNamespace(type=ChatType.SUPERGROUP, is_forum=True)

    async def get_me(self):
        return SimpleNamespace(id=55)

    async def get_chat_member(self, *args):
        return SimpleNamespace(can_manage_topics=True)

    async def get_webhook_info(self):
        return SimpleNamespace(url="")

    async def get_updates(self, **kwargs):
        if mode == "crash":
            raise RuntimeError("injected polling crash")
        if mode == "stopped":
            self.owner._stopped.set()
            return []
        # Simulate a normal server shutdown request while polling is active.
        server.should_exit = True
        await asyncio.Event().wait()

class TestRelay(relay.TelegramRelay):
    def __init__(self, settings):
        transport = FakeTransport()
        super().__init__(settings, bot=transport)
        transport.owner = self

main.TelegramRelay = relay.TelegramRelay = TestRelay
settings = replace(
    Settings(), database_path=database, telegram_bot_token="fake-token",
    telegram_admin_chat_id="-1001", telegram_admin_user_ids=(42,),
    telegram_polling_enabled=True, telegram_relay=True,
    web_contact_api=channel == "http", captcha_enabled=False,
    telegram_website_topic_id=700, rate_limit_secret="fake-limit-secret",
    host="127.0.0.1", port=0, log_level="ERROR",
)
Settings.from_files = classmethod(lambda cls, *args, **kwargs: settings)
try:
    cli.main(["--config", "unused-test-config.yaml"])
finally:
    # This check runs before process exit, so OS cleanup cannot hide a leaked
    # process lock from a failed startup or a stopped poller.
    with ProcessLock(database):
        with Path(marker).open("a", encoding="utf-8") as output:
            output.write("lock-released\n")
'''


@pytest.mark.parametrize("channel", ["http", "telegram"])
@pytest.mark.parametrize("mode", ["startup", "stopped", "crash"])
def test_cli_polling_failure_exits_nonzero_and_can_restart(tmp_path, mode, channel):
    database = tmp_path / "relay.sqlite3"
    marker = tmp_path / "cleanup.txt"
    store = ConversationStore(database)
    store.claim_delivery(9, 10, -1001)
    store.delivery_state(9, 10, -1001, "uncertain")

    result = subprocess.run(
        [sys.executable, "-c", CLI_FAULT_INJECTION, str(database), str(marker), mode, channel],
        cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=20,
        env={**os.environ, 'PYTHONPATH': str(Path(__file__).parents[1] / 'src')},
    )
    assert result.returncode != 0, result.stdout + result.stderr
    expected_error = {
        "startup": "injected startup failure",
        "stopped": "Telegram polling stopped unexpectedly",
        "crash": "Telegram polling failed (RuntimeError)",
    }[mode]
    assert expected_error in result.stderr
    if mode == "crash":
        assert "injected polling crash" not in result.stderr
    assert marker.read_text(encoding="utf-8") == "transport-closed\nlock-released\n"
    assert store.delivery_records(state="uncertain") == [(9, 10, -1001, "uncertain")]

    restart_marker = tmp_path / "restart.txt"
    restart = subprocess.run(
        [sys.executable, "-c", CLI_FAULT_INJECTION, str(database), str(restart_marker), "shutdown", "http"],
        cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=20,
        env={**os.environ, 'PYTHONPATH': str(Path(__file__).parents[1] / 'src')},
    )
    assert restart.returncode == 0, restart.stdout + restart.stderr
    assert restart_marker.read_text(encoding="utf-8") == "transport-closed\nlock-released\n"
    assert store.delivery_records(state="uncertain") == [(9, 10, -1001, "uncertain")]
