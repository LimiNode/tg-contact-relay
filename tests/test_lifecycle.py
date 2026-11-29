from __future__ import annotations

import asyncio
import time
from dataclasses import replace

from fastapi.testclient import TestClient

from tg_contact_relay import main
from tg_contact_relay.config import Settings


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
        self.stopped = False
        self.event = asyncio.Event()
        self.__class__.instances.append(self)

    async def validate_telegram(self):
        return None

    async def run(self, *, validated=False, locked=False):
        assert validated and locked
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


def test_polling_start_failure_is_degraded_and_does_not_break_health(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "TelegramRelay", BrokenRelay)
    app = main.create_app(polling_settings(tmp_path))
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 503
        assert response.json()["status"] == "degraded"


def test_process_lock_is_released_after_normal_shutdown(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "TelegramRelay", StableRelay)
    first = main.create_app(polling_settings(tmp_path))
    with TestClient(first) as client:
        assert client.get("/healthz").status_code == 200
    second = main.create_app(polling_settings(tmp_path))
    with TestClient(second) as client:
        assert client.get("/healthz").status_code == 200
