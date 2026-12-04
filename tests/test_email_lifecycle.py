from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from tg_contact_relay import cli, main
from tg_contact_relay.config import Settings
from tg_contact_relay.process_lock import ProcessLock


def email_settings(tmp_path, **values):
    defaults = dict(
        database_path=str(tmp_path / "relay.sqlite3"),
        telegram_bot_token="fake-token",
        telegram_admin_chat_id="-1001",
        telegram_relay=False,
        telegram_polling_enabled=False,
        web_contact_api=False,
        email_enabled=True,
        email_imap_host="imap.example.test",
        email_username="private@example.test",
        email_app_password="private-password",
        telegram_email_topic_id=99,
    )
    defaults.update(values)
    return replace(Settings(), **defaults)


class StableEmail:
    instances = []

    def __init__(self, settings, telegram):
        from tg_contact_relay.storage import ConversationStore
        ConversationStore(settings.database_path)
        self.settings = settings
        self.telegram = telegram
        self.health = "starting"
        self.stopped = False
        self.event = asyncio.Event()
        self.__class__.instances.append(self)

    async def run(self):
        self.health = "ok"
        self.diagnostics.progress('email', success=True, poll=True)
        await self.event.wait()
        self.health = "stopped"

    def stop(self):
        self.stopped = True
        self.event.set()


class OneShotEmail(StableEmail):
    async def run(self):
        self.health = "stopped"


class StartingEmail(StableEmail):
    async def run(self):
        await self.event.wait()


class FailedEmail(StableEmail):
    async def run(self):
        raise RuntimeError("private-mailbox-and-password-must-not-leak")


def test_email_health_connection_status_and_shutdown_cleanup(monkeypatch, tmp_path):
    StableEmail.instances.clear()
    monkeypatch.setattr(main, "EmailRelay", StableEmail)
    settings = email_settings(tmp_path)
    app = main.create_app(settings)
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200 and response.json() == {"status": "ok", "email": "ok"}
        worker = StableEmail.instances[0]
        worker.health = "degraded"
        response = client.get("/healthz")
        assert response.status_code == 503
        assert response.json() == {"status": "degraded", "email": "degraded"}
        assert settings.email_username not in response.text
        assert settings.email_app_password not in response.text
        worker.health = "ok"
        assert client.get("/healthz").status_code == 200
    assert worker.stopped
    with ProcessLock(settings.database_file):
        pass


def test_email_is_not_healthy_before_its_first_successful_check(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "EmailRelay", StartingEmail)
    with TestClient(main.create_app(email_settings(tmp_path))) as client:
        response = client.get("/healthz")
        assert response.status_code == 503
        assert response.json() == {"status": "degraded", "email": "starting"}


@pytest.mark.parametrize("worker_type", [OneShotEmail, FailedEmail])
def test_unexpected_email_worker_stop_degrades_health_and_requests_exit(monkeypatch, tmp_path, caplog, worker_type):
    monkeypatch.setattr(main, "EmailRelay", worker_type)
    stopped = []
    app = main.create_app(email_settings(tmp_path), on_email_failure=lambda: stopped.append(True))
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 503
        assert response.json()["email"] in {"stopped", "failed"}
    assert stopped == [True]
    assert "private-mailbox-and-password-must-not-leak" not in caplog.text


def test_email_startup_constructor_failure_releases_process_lock(monkeypatch, tmp_path):
    def broken_worker(settings, telegram):
        raise RuntimeError("Email initialization failed")
    monkeypatch.setattr(main, "EmailRelay", broken_worker)
    settings = email_settings(tmp_path)
    with pytest.raises(RuntimeError, match="Email initialization failed"):
        with TestClient(main.create_app(settings)):
            pytest.fail("Email startup failure was swallowed")
    with ProcessLock(settings.database_file):
        pass


def test_no_http_email_mode_cancels_worker_cleanly(monkeypatch, tmp_path):
    StableEmail.instances.clear()
    monkeypatch.setattr(main, "EmailRelay", StableEmail)
    settings = email_settings(tmp_path)
    async def run():
        task = asyncio.create_task(cli.run_workers_without_http(settings))
        for _ in range(50):
            if StableEmail.instances and StableEmail.instances[0].health == "ok":
                break
            await asyncio.sleep(.001)
        assert StableEmail.instances[0].health == "ok"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert StableEmail.instances[0].stopped
    with ProcessLock(settings.database_file):
        pass


def test_cli_email_only_opens_no_http_socket(monkeypatch, tmp_path):
    settings = email_settings(tmp_path)
    monkeypatch.setattr(Settings, "from_files", classmethod(lambda cls, *args, **kwargs: settings))
    monkeypatch.setattr(main, "EmailRelay", OneShotEmail)
    import uvicorn
    def forbidden(*args, **kwargs):
        pytest.fail("Email-only instance tried to open a listener")
    monkeypatch.setattr(uvicorn, "Server", forbidden)
    with pytest.raises(RuntimeError, match="communication worker stopped"):
        cli.main(["--config", "not-used.yaml"])


def test_polling_and_email_share_one_lock_and_one_lifetime(monkeypatch, tmp_path):
    from tests.test_lifecycle import StableRelay
    StableEmail.instances.clear()
    StableRelay.instances.clear()
    monkeypatch.setattr(main, "EmailRelay", StableEmail)
    monkeypatch.setattr(main, "TelegramRelay", StableRelay)
    settings = email_settings(tmp_path, telegram_relay=True, telegram_polling_enabled=True, telegram_admin_user_ids=(42,))
    with TestClient(main.create_app(settings)) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "polling": "running", "email": "ok"}
    assert StableEmail.instances[0].stopped and StableRelay.instances[0].stopped
    with ProcessLock(settings.database_file):
        pass
