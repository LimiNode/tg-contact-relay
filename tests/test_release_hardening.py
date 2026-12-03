from __future__ import annotations

import asyncio
import html
import json
import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from tests.test_contact_relay import FakeCaptcha, make_client, payload
from tg_contact_relay.main import create_app
from tg_contact_relay.rate_limit import RateLimiter, RateLimitExceeded
from tg_contact_relay.recovery import main as recover
from tg_contact_relay.storage import ConversationStore
from tg_contact_relay.telegram import TelegramClient, TelegramRejectedError, TelegramTransportError


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("consent", [{}, {"consent": False}, {"consent": True}, {"consent": True, "consent_version": "old"}, {"consent": "true", "consent_version": "2026-12-04"}])
def test_required_consent_cannot_be_bypassed_by_legacy_email(tmp_path, legacy, consent):
    original, telegram = make_client(tmp_path)
    settings = replace(original.app.state.settings, require_consent=True, consent_version="2026-12-04")
    client = TestClient(create_app(settings, captcha=FakeCaptcha(), telegram=telegram))
    data = {**payload(), **consent}
    if not legacy:
        data["reply_contact"] = data.pop("email")
    assert client.post("/api/v1/contact", json=data).status_code == 422
    assert telegram.messages == []


def test_verified_consent_is_in_notification_without_a_new_database(tmp_path):
    original, telegram = make_client(tmp_path)
    settings = replace(original.app.state.settings, require_consent=True, consent_version="2026-12-04")
    client = TestClient(create_app(settings, captcha=FakeCaptcha(), telegram=telegram))
    data = {**payload(), "consent": True, "consent_version": "2026-12-04"}
    assert client.post("/api/v1/contact", json=data, headers={"Accept-Language": "ru"}).status_code == 202
    assert telegram.messages[0]["consent_note"] == "Согласие на обработку данных получено. Версия документа 2026-12-04."
    with sqlite3.connect(settings.database_file) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables == {"rate_events", "sqlite_sequence"}


def test_invalid_unicode_is_rejected_before_delivery(tmp_path):
    client, telegram = make_client(tmp_path)
    body = json.dumps({**payload(), "message": "broken\ud800"})
    response = client.post("/api/v1/contact", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert "broken" not in response.text
    assert telegram.messages == []


def test_incoming_map_has_a_bound_and_expired_keys_are_cleaned(tmp_path):
    limiter = RateLimiter(tmp_path / "rate.sqlite3", "secret", incoming_limit=2, incoming_max_keys=2)
    limiter.check_incoming("first", now=1)
    limiter.check_incoming("second", now=2)
    with pytest.raises(RateLimitExceeded):
        limiter.check_incoming("third", now=3)
    limiter.check_incoming("first", now=4)
    with pytest.raises(RateLimitExceeded):
        limiter.check_incoming("first", now=5)
    assert len(limiter._incoming) == 2
    limiter.cleanup(now=65)
    assert not limiter._incoming
    limiter.check_incoming("third", now=65)


def test_short_ip_window_preserves_global_daily_count(tmp_path):
    path = tmp_path / "rate.sqlite3"
    limiter = RateLimiter(path, "secret", window_seconds=10, global_per_day=1)
    limiter.commit(limiter.reserve("203.0.113.1", now=1))
    limiter.cleanup(now=12)
    with pytest.raises(RateLimitExceeded) as error:
        limiter.reserve("203.0.113.2", now=12)
    assert error.value.scope == "global"
    limiter.cleanup(now=86402)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM rate_events").fetchone()[0] == 0


def test_long_unicode_notification_is_split_without_losing_text(monkeypatch):
    delivered = []
    async def send(self, text, **kwargs):
        delivered.append((text, kwargs))
    monkeypatch.setattr(TelegramClient, "send_text", send)
    client = TelegramClient("fake", "-1001", website_topic_id=99)
    content = "😀<&" * 1000
    asyncio.run(client.send_contact(subject="other", name="😀" * 100, reply_contact="😀" * 512, message=content, consent_note="Consent version 2026-12-04"))
    assert len(delivered) > 1
    decoded = [html.unescape(item[0]) for item in delivered]
    assert content in "".join(decoded)
    assert "Consent version 2026-12-04" in "".join(decoded)
    assert all(len(item.encode("utf-16-le")) <= 8000 for item in decoded)
    assert all(item[1]["topic_id"] == 99 for item in delivered)
    assert all("&lt;" in item[0] or "&gt;" in item[0] or "😀" in item[0] for item in delivered)


def test_partial_rejection_is_uncertain(monkeypatch):
    sent = []
    async def send(self, text, **kwargs):
        if sent:
            raise TelegramRejectedError("rejected")
        sent.append(text)
    monkeypatch.setattr(TelegramClient, "send_text", send)
    with pytest.raises(TelegramTransportError, match="partially"):
        asyncio.run(TelegramClient("fake", "-1001").send_contact(subject="other", name="", reply_contact="@test", message="😀" * 3000))
    assert len(sent) == 1


def test_email_inspection_reads_only_metadata(tmp_path, capsys):
    path = tmp_path / "relay.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE email_deliveries(mailbox TEXT, folder TEXT, uidvalidity INTEGER, uid INTEGER, state TEXT, updated_at REAL)")
        conn.execute("INSERT INTO email_deliveries VALUES ('digest', 'INBOX', 4, 17, 'uncertain', 123)")
    recover(["--database", str(path), "email-list"])
    assert "digest\tINBOX\t4\t17\tuncertain\t123" in capsys.readouterr().out
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == 1


def test_purging_closed_routes_keeps_delivery_and_rate_guards(tmp_path, capsys):
    path = tmp_path / "relay.sqlite3"
    store = ConversationStore(path)
    store.create_dialog(9, 701)
    store.add_route(admin_message_id=50, user_message_id=10, user_id=9, thread_id=701)
    store.claim_delivery(9, 10, -1001)
    with pytest.raises(SystemExit, match="Close the conversation"):
        recover(["--database", str(path), "purge-routes", "--user-id", "9"])
    store.set_status(9, "closed")
    recover(["--database", str(path), "purge-routes", "--user-id", "9"])
    assert "Removed 1 Reply routes" in capsys.readouterr().out
    assert store.route_for_user_message(9, 10) is None
    assert not store.claim_delivery(9, 10, -1001)
