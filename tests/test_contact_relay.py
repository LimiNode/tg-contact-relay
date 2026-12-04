from __future__ import annotations

from pathlib import Path
from dataclasses import replace

import pytest
import yaml
from fastapi.testclient import TestClient
from tg_contact_relay.captcha import CaptchaError
from tg_contact_relay.config import Settings
from tg_contact_relay.locales import Locales
from tg_contact_relay.main import create_app
import tg_contact_relay.main as main_module
from tg_contact_relay.rate_limit import RateLimitExceeded, RateLimiter
from tg_contact_relay.telegram import TelegramError, TelegramRejectedError, TelegramTransportError, format_message
from tg_contact_relay.telegram import TelegramClient
from tg_contact_relay.storage import ConversationStore

class FakeCaptcha:
    def __init__(self): self.tokens = set()
    async def verify(self, token, *, remote_ip=None):
        if token in self.tokens: raise CaptchaError("reused")
        self.tokens.add(token); return True

class FakeTelegram:
    def __init__(self, fail=False, error=TelegramError): self.messages = []; self.fail = fail; self.error = error
    async def send_contact(self, **kwargs):
        if self.fail: raise self.error("offline")
        self.messages.append(kwargs)

class RejectCaptcha(FakeCaptcha):
    async def verify(self, token, *, remote_ip=None):
        return False

def make_client(tmp_path: Path, *, max_requests=3, global_limit=100, telegram=None, strict=False):
    settings = replace(Settings.from_env(), telegram_bot_token="token", telegram_chat_id="chat", telegram_admin_chat_id="chat", telegram_admin_user_ids=(42,), telegram_website_topic_id=42, telegram_polling_enabled=False, turnstile_secret_key="secret", turnstile_expected_hostname="example.test", rate_limit_secret="test-secret", rate_limit_max_requests=max_requests, global_rate_limit_per_day=global_limit, database_path=str(tmp_path / "relay.sqlite3"), allowed_origins=("https://example.test",), trusted_proxy_ips=("127.0.0.1",), web_contact_api=True, captcha_enabled=True)
    if strict:
        settings = replace(settings, contact_validation_mode='strict')
    captcha, telegram = FakeCaptcha(), telegram or FakeTelegram()
    return TestClient(create_app(settings, captcha=captcha, telegram=telegram)), telegram

def payload(token="token"):
    return {"subject": "collaboration", "name": "Ada", "email": "ada@example.org", "message": "Hello", "captcha_token": token}


@pytest.mark.parametrize('value', ['+7 900 000 00 00', '@bare_handle', 'arbitrary text',
    'https://t.me.evil.test/valid_user', 'https://evil@t.me/valid_user', '\nada@example.org'])
@pytest.mark.parametrize('field', ['reply_contact', 'email'])
def test_strict_contact_rejected_before_captcha_or_delivery(tmp_path, value, field):
    client, telegram = make_client(tmp_path, strict=True)
    data = {**payload(), field: value}
    assert client.post('/api/v1/contact', json=data).status_code == 422
    assert not client.app.state.captcha.tokens
    assert not telegram.messages


@pytest.mark.parametrize('field,value', [('email', 'ada@example.org'),
    ('reply_contact', 'https://t.me/valid_user'), ('reply_contact', 'почта@пример.рф')])
def test_strict_accepts_contact_and_preserves_delivery_controls(tmp_path, field, value):
    client, telegram = make_client(tmp_path, strict=True, max_requests=1)
    data = payload()
    data.pop('email')
    data[field] = value
    assert client.post('/api/v1/contact', json=data).status_code == 202
    assert telegram.messages[0][field] == value
    assert client.post('/api/v1/contact', json=data).status_code == 400  # CAPTCHA replay
    data['captcha_token'] = 'fresh'
    assert client.post('/api/v1/contact', json=data).status_code == 429


def test_strict_contact_does_not_bypass_required_consent(tmp_path):
    settings = replace(Settings.from_env(), telegram_bot_token='token', telegram_chat_id='chat',
        telegram_admin_chat_id='chat', telegram_website_topic_id=42, telegram_polling_enabled=False,
        rate_limit_secret='test-secret', database_path=str(tmp_path / 'consent.sqlite3'),
        web_contact_api=True, captcha_enabled=False, contact_validation_mode='strict',
        require_consent=True, consent_version='2026-12-04')
    telegram = FakeTelegram()
    client = TestClient(create_app(settings, telegram=telegram))
    assert client.post('/api/v1/contact', json=payload()).status_code == 422
    assert not telegram.messages
    data = {**payload(), 'consent': True, 'consent_version': '2026-12-04'}
    assert client.post('/api/v1/contact', json=data).status_code == 202

def test_health_does_not_expose_secrets(tmp_path):
    client, _ = make_client(tmp_path)
    assert client.get("/healthz").json() == {"status": "ok"}

def test_health_is_degraded_when_required_polling_stops(tmp_path, monkeypatch):
    settings = replace(Settings.from_env(), telegram_bot_token="token", telegram_chat_id="chat", telegram_admin_chat_id="chat", telegram_admin_user_ids=(42,), telegram_website_topic_id=42, telegram_polling_enabled=True, turnstile_secret_key="secret", rate_limit_secret="test-secret", database_path=str(tmp_path / "relay.sqlite3"), allowed_origins=(), trusted_proxy_ips=(), web_contact_api=True, captcha_enabled=False)

    class StoppedRelay:
        def __init__(self, settings): pass
        async def validate_telegram(self): pass
        async def run(self, **kwargs): return
        async def stop(self): pass

    monkeypatch.setattr(main_module, "TelegramRelay", StoppedRelay)
    with TestClient(create_app(settings, telegram=FakeTelegram())) as client:
        response = client.get("/healthz")
        assert response.status_code == 503
        assert response.json()["status"] == "degraded"
        assert response.json()["polling"] == "stopped"

def test_health_is_degraded_when_polling_crashes(tmp_path, monkeypatch):
    settings = replace(Settings.from_env(), telegram_bot_token="token", telegram_chat_id="chat", telegram_admin_chat_id="chat", telegram_admin_user_ids=(42,), telegram_website_topic_id=42, telegram_polling_enabled=True, turnstile_secret_key="secret", rate_limit_secret="test-secret", database_path=str(tmp_path / "relay.sqlite3"), allowed_origins=(), trusted_proxy_ips=(), web_contact_api=True, captcha_enabled=False)

    class CrashedRelay:
        def __init__(self, settings): pass
        async def validate_telegram(self): pass
        async def run(self, **kwargs): raise RuntimeError("fault injection")
        async def stop(self): pass

    monkeypatch.setattr(main_module, "TelegramRelay", CrashedRelay)
    with TestClient(create_app(settings, telegram=FakeTelegram())) as client:
        response = client.get("/healthz")
        assert response.status_code == 503
        assert response.json()["polling"] == "failed"

def test_valid_request_and_captcha_replay(tmp_path):
    client, telegram = make_client(tmp_path)
    assert client.post("/api/v1/contact", json=payload()).status_code == 202
    assert telegram.messages[0]["email"] == "ada@example.org"
    assert client.post("/api/v1/contact", json=payload()).status_code == 400


@pytest.mark.parametrize("contact", ["Telegram: @username", "https://example.test/профиль", "+7 900 000 00 00", "a" * 512])
def test_reply_contact_without_legacy_email(tmp_path, contact):
    client, telegram = make_client(tmp_path)
    data = payload()
    del data["email"]
    data["reply_contact"] = contact
    assert client.post("/api/v1/contact", json=data).status_code == 202
    assert telegram.messages[0]["reply_contact"] == contact
    assert "email" not in telegram.messages[0]
    assert client.post("/api/v1/contact", json=data).status_code == 400


@pytest.mark.parametrize("contact", [None, "", "  ", "x" * 513, "x\x00y", "x\ny", "x\ty", "x\u2028y"])
def test_rejects_missing_or_malformed_reply_contact(tmp_path, contact):
    client, telegram = make_client(tmp_path)
    data = payload()
    del data["email"]
    if contact is not None:
        data["reply_contact"] = contact
    assert client.post("/api/v1/contact", json=data).status_code == 422
    assert telegram.messages == []


def test_reply_contact_takes_precedence_over_valid_email(tmp_path):
    client, telegram = make_client(tmp_path)
    data = {**payload(), "reply_contact": " @username "}
    assert client.post("/api/v1/contact", json=data, headers={"Accept-Language": "ru"}).status_code == 202
    notification = telegram.messages[0]
    assert notification["reply_contact"] == "@username"
    assert notification["labels"]["contact_reply_contact"] == "Контакт для ответа"
    assert "email" not in notification


def test_validation_and_honeypot(tmp_path):
    client, _ = make_client(tmp_path)
    invalid = payload(); invalid["email"] = "bad"
    assert client.post("/api/v1/contact", json=invalid).status_code == 422
    honey = payload("new-token"); honey["website"] = "bot"
    assert client.post("/api/v1/contact", json=honey).status_code == 400

def test_empty_or_overlong_fields_and_missing_captcha_are_rejected(tmp_path):
    client, _ = make_client(tmp_path)
    blank = payload(); blank["message"] = "   "
    assert client.post("/api/v1/contact", json=blank).status_code == 422
    long_name = payload(); long_name["name"] = "x" * 101
    assert client.post("/api/v1/contact", json=long_name).status_code == 422
    missing_captcha = payload(); del missing_captcha["captcha_token"]
    assert client.post("/api/v1/contact", json=missing_captcha).status_code == 400

def test_invalid_captcha_is_rejected(tmp_path):
    settings = replace(Settings.from_env(), telegram_bot_token="token", telegram_chat_id="chat", telegram_admin_chat_id="chat", telegram_website_topic_id=42, turnstile_secret_key="secret", turnstile_expected_hostname="example.test", rate_limit_secret="test-secret", allowed_origins=(), web_contact_api=True, captcha_enabled=True)
    client = TestClient(create_app(settings, captcha=RejectCaptcha(), telegram=FakeTelegram()))
    assert client.post("/api/v1/contact", json=payload()).status_code == 400

def test_ip_limit_persists_after_recreating_app(tmp_path):
    client, _ = make_client(tmp_path, max_requests=1)
    assert client.post("/api/v1/contact", json=payload()).status_code == 202
    client2, _ = make_client(tmp_path, max_requests=1)
    assert client2.post("/api/v1/contact", json=payload("second-token")).status_code == 429

def test_global_limit_applies_across_ips(tmp_path):
    client, _ = make_client(tmp_path, global_limit=1)
    headers = {"X-Forwarded-For": "203.0.113.8"}
    assert client.post("/api/v1/contact", json=payload(), headers=headers).status_code == 202
    assert client.post("/api/v1/contact", json=payload("second"), headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 429

def test_forwarded_for_is_used_only_from_trusted_proxy(tmp_path):
    client, telegram = make_client(tmp_path)
    response = client.post("/api/v1/contact", json=payload(), headers={"X-Forwarded-For": "203.0.113.8"})
    assert response.status_code == 202
    assert telegram.messages[0].get("ip", "127.0.0.1") == "127.0.0.1"

def test_telegram_failure_releases_reservation(tmp_path):
    client, _ = make_client(tmp_path, max_requests=1, telegram=FakeTelegram(fail=True, error=TelegramRejectedError))
    assert client.post("/api/v1/contact", json=payload()).status_code == 502
    # A later delivery can reserve the released slot.
    client2, _ = make_client(tmp_path, max_requests=1)
    assert client2.post("/api/v1/contact", json=payload("retry")).status_code == 202

def test_telegram_transport_failure_is_uncertain_and_not_retried_automatically(tmp_path):
    client, _ = make_client(tmp_path, max_requests=1, telegram=FakeTelegram(fail=True, error=TelegramTransportError))
    response = client.post("/api/v1/contact", json=payload())
    assert response.status_code == 503
    assert "uncertain" in response.json()["detail"]
    client2, _ = make_client(tmp_path, max_requests=1)
    assert client2.post("/api/v1/contact", json=payload("retry")).status_code == 429

def test_cors_is_limited_to_configured_origin(tmp_path):
    client, _ = make_client(tmp_path)
    ok = client.options("/api/v1/contact", headers={"Origin": "https://example.test", "Access-Control-Request-Method": "POST"})
    bad = client.options("/api/v1/contact", headers={"Origin": "https://evil.test", "Access-Control-Request-Method": "POST"})
    assert ok.headers.get("access-control-allow-origin") == "https://example.test"
    assert "access-control-allow-origin" not in bad.headers

def test_rate_limiter_concurrent_reservations_are_atomic(tmp_path):
    limiter = RateLimiter(tmp_path / "atomic.sqlite3", "secret", max_requests=3, window_seconds=86400, global_per_day=100)
    from concurrent.futures import ThreadPoolExecutor
    def reserve():
        try: limiter.reserve("203.0.113.20"); return True
        except RateLimitExceeded: return False
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda _: reserve(), range(10)))
    assert sum(results) == 3

def test_html_escaping():
    body = format_message(subject="<x>", name="A&B", email="a@example.org", message="<script>")
    assert "&lt;x&gt;" in body and "&lt;script&gt;" in body and "A&amp;B" in body
    assert "<script>" not in body
    body = format_message(subject="x", name="", reply_contact="@someone <b>&", message="m")
    assert "<b>Contact information:</b> @someone &lt;b&gt;&amp;" in body

def test_contact_notification_uses_configured_labels_and_short_language(tmp_path):
    client, telegram = make_client(tmp_path)
    data = payload()
    data["subject"] = "research"
    response = client.post("/api/v1/contact", json=data, headers={"Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7"})
    assert response.status_code == 202
    notification = telegram.messages[0]
    assert notification["locale"] == "ru"
    assert notification["subject_label"] == "Исследование"
    assert notification["labels"]["contact_title"] == "Новое обращение"
    assert notification["labels"]["contact_locale"] == "Язык"

def test_format_message_uses_configured_contact_copy():
    body = format_message(
        subject="research", subject_label="Исследование", name="", email="a@example.org", message="тест", locale="ru",
        labels={"contact_title": "Новое обращение", "contact_subject": "Тема", "contact_email": "Почта", "contact_message": "Сообщение", "contact_locale": "Язык", "contact_name": "Имя"},
    )
    assert "<b>Новое обращение</b>" in body
    assert "<b>Тема:</b> Исследование" in body
    assert "<b>Язык:</b> ru" in body
    assert "<b>Имя:</b>" not in body


def test_existing_custom_locales_get_reply_contact_label(tmp_path):
    locale_files = Path(main_module.__file__).with_name("default_locales")
    for language in ("en", "ru"):
        legacy = yaml.safe_load((locale_files / f"{language}.yaml").read_text(encoding="utf-8"))
        del legacy["contact_reply_contact"]
        (tmp_path / f"{language}.yaml").write_text(yaml.safe_dump(legacy), encoding="utf-8")
    locales = Locales(tmp_path, ("en", "ru"), "en")
    assert locales.get("contact_reply_contact", "en") == "Contact information"
    assert locales.get("contact_reply_contact", "ru") == "Контакт для ответа"


def test_telegram_adapter_separates_rejection_from_transport(monkeypatch):
    class Response:
        def __init__(self, status_code, body): self.status_code = status_code; self.body = body
        def json(self): return self.body

    class Client:
        response = Response(400, {"ok": False, "description": "Bad Request"})
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def post(self, *args, **kwargs): return self.response

    import tg_contact_relay.telegram as telegram_module
    monkeypatch.setattr(telegram_module.httpx, "AsyncClient", lambda **kwargs: Client())
    client = TelegramClient("token", "chat")
    import asyncio
    try:
        asyncio.run(client.send_contact(subject="x", name="", email="a@b.test", message="m"))
    except TelegramRejectedError:
        pass
    else:
        raise AssertionError("Telegram rejection was not classified")

    class ServerErrorClient(Client):
        response = Response(503, {"not": "safe to interpret"})
    monkeypatch.setattr(telegram_module.httpx, "AsyncClient", lambda **kwargs: ServerErrorClient())
    try:
        asyncio.run(client.send_contact(subject="x", name="", email="a@b.test", message="m"))
    except TelegramTransportError:
        pass
    else:
        raise AssertionError("Telegram transport uncertainty was not classified")

    class InconclusiveClient(Client):
        response = Response(408, {"description": "a provider response may include private data"})

    monkeypatch.setattr(telegram_module.httpx, "AsyncClient", lambda **kwargs: InconclusiveClient())
    with pytest.raises(TelegramTransportError, match="inconclusive"):
        asyncio.run(client.send_text("mail body", topic_id=73))

def test_conversation_routes_and_update_dedup_persist(tmp_path):
    path = tmp_path / "routes.sqlite3"
    store = ConversationStore(path)
    dialog = store.create_dialog(2**40, 1234)
    assert store.get_dialog(2**40) == dialog
    assert store.get_dialog_by_thread(1234) == dialog
    store.add_route(admin_message_id=77, user_message_id=88, user_id=dialog.user_id, thread_id=dialog.thread_id)
    assert store.route_for_admin_message(77) == (dialog.user_id, 88, 1234)
    assert store.route_for_user_message(dialog.user_id, 88) == (dialog.user_id, 77, 1234)
    other = store.create_dialog(2**40 + 1, 1235)
    store.add_route(admin_message_id=78, user_message_id=88, user_id=other.user_id, thread_id=other.thread_id)
    assert store.route_for_user_message(dialog.user_id, 88) == (dialog.user_id, 77, 1234)
    assert store.route_for_user_message(other.user_id, 88) == (other.user_id, 78, 1235)
    assert store.remember_update(10) is True
    assert store.remember_update(10) is False
    store2 = ConversationStore(path)
    assert store2.get_dialog(2**40) == dialog
    assert store2.route_for_admin_message(77) == (dialog.user_id, 88, 1234)
    assert store2.allow_user_message(42, limit=1, window_seconds=60) is True
    assert store2.allow_user_message(42, limit=1, window_seconds=60) is False
    limited_path = tmp_path / "two-limits.sqlite3"
    limited = ConversationStore(limited_path)
    limits = ((20, 86400), (3, 60))
    assert [limited.reserve_user_message(99, limits) for _ in range(3)] == [None, None, None]
    assert (limited.reserve_user_message(99, limits) or 0) > 0

