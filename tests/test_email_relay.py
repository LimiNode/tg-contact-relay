from __future__ import annotations

import asyncio
import imaplib
import sqlite3
import ssl
import threading
from dataclasses import replace
from email.errors import HeaderParseError
from email.message import EmailMessage
from email.policy import SMTP

import pytest

from tg_contact_relay import email_relay
from tg_contact_relay.config import Settings
from tg_contact_relay.telegram import TelegramRejectedError, TelegramTransportError


MAIL = b"From: Sender <synthetic@example.test>\r\nSubject: Test\r\n\r\nBody\r\n"


class Mailbox:
    def __init__(self):
        self.validity = 71
        self.next_uid = 10
        self.messages = {9: MAIL}
        self.commands = []
        self.fail_connect_once = False

    def install(self, monkeypatch):
        def connect(host, port, **kwargs):
            self.commands.append(("CONNECT", host, port, kwargs))
            if self.fail_connect_once:
                self.fail_connect_once = False
                raise TimeoutError("synthetic@example.test")
            return self
        monkeypatch.setattr(email_relay, "_BoundedIMAP", connect)

    def add(self, raw=MAIL):
        uid = self.next_uid
        self.messages[uid] = raw
        self.next_uid += 1
        return uid

    def login(self, username, password):
        self.commands.append(("LOGIN", username, password))
        return "OK", []

    def select(self, folder, *, readonly):
        self.commands.append(("SELECT", folder, readonly))
        return "OK", []

    def response(self, name):
        number = self.validity if name == "UIDVALIDITY" else self.next_uid
        return name, [str(number).encode()]

    def uid(self, command, *args):
        self.commands.append((command, *args))
        if command == "SEARCH":
            first, last = map(int, args[2].split(":"))
            matches = [uid for uid in self.messages if first <= uid <= last]
            return "OK", [" ".join(map(str, matches)).encode()]
        if command == "FETCH":
            uid = int(args[0])
            if uid not in self.messages:
                return "OK", [None]
            limit = int(args[1].rsplit(".", 1)[1].split(">")[0])
            raw = self.messages[uid][:limit]
            return "OK", [(f"1 (BODY[]<0> {{{len(raw)}}}".encode(), raw), f" UID {uid})".encode()]
        assert command == "STORE"
        return "OK", []

    def shutdown(self):
        self.commands.append(("SHUTDOWN",))


class Telegram:
    def __init__(self):
        self.texts = []
        self.documents = []
        self.text_error = None
        self.document_error = None

    async def send_text(self, text, *, topic_id):
        self.texts.append((text, topic_id))
        if self.text_error:
            raise self.text_error
        return 501

    async def send_document(self, filename, content, *, topic_id, reply_to_message_id=None):
        assert reply_to_message_id == 501
        self.documents.append((filename, content, topic_id))
        if self.document_error:
            raise self.document_error


@pytest.fixture
def relay_settings(tmp_path):
    return replace(
        Settings(),
        database_path=str(tmp_path / "relay.sqlite3"),
        email_imap_host="imap.example.test",
        email_username="inbox@example.test",
        email_app_password="synthetic-key",
        telegram_email_topic_id=217,
    )


def delivery_states(settings):
    with sqlite3.connect(settings.database_file) as conn:
        return conn.execute(
            "SELECT uidvalidity, uid, state FROM email_deliveries ORDER BY uidvalidity, uid"
        ).fetchall()


@pytest.mark.asyncio
async def test_uid_cursor_leaves_existing_mail_and_forwards_already_read_mail_once(monkeypatch, relay_settings):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(relay_settings, telegram)
    await relay.poll_once()
    assert telegram.texts == []
    uid = mail.add()
    await relay.poll_once()
    await email_relay.EmailRelay(relay_settings, telegram).poll_once()
    assert delivery_states(relay_settings) == [(mail.validity, uid, "delivered")]
    assert telegram.texts == [("New email\nFrom: Sender <synthetic@example.test>\nSubject: Test\n\nBody", 217)]
    assert ("SELECT", '"INBOX"', True) in mail.commands
    assert ("SEARCH", None, "UID", "10:10") in mail.commands
    assert [command for command in mail.commands if command[0] == "FETCH"] == [
        ("FETCH", "10", f"(UID BODY.PEEK[]<0.{relay_settings.email_max_message_bytes + 1}>)")
    ]
    assert not any(command[0] == "STORE" for command in mail.commands)
    assert b"synthetic@example.test" not in relay_settings.database_file.read_bytes()


@pytest.mark.asyncio
async def test_opt_in_import_and_mark_read_and_changed_uidvalidity(monkeypatch, relay_settings):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    settings = replace(relay_settings, email_import_existing_messages=True, email_mark_as_read=True)
    await email_relay.EmailRelay(settings, telegram).poll_once()
    assert ("STORE", "9", "+FLAGS.SILENT", "(\\Seen)") in mail.commands
    mail.validity += 1
    relay = email_relay.EmailRelay(settings, telegram)
    await relay.poll_once()
    assert len(telegram.texts) == 1
    uid = mail.add()
    await relay.poll_once()
    assert delivery_states(settings) == [(71, 9, "delivered"), (72, uid, "delivered")]
    assert len(telegram.texts) == 2


@pytest.mark.asyncio
async def test_historical_search_advances_in_bounded_uid_windows(monkeypatch, relay_settings):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    mail.next_uid = 10_004
    mail.messages = {10_003: MAIL}
    settings = replace(relay_settings, email_import_existing_messages=True)
    relay = email_relay.EmailRelay(settings, telegram)
    await relay.poll_once()
    assert telegram.texts == []
    await relay.poll_once()
    searches = [command for command in mail.commands if command[0] == "SEARCH"]
    assert searches == [("SEARCH", None, "UID", "1:10000"), ("SEARCH", None, "UID", "10001:10003")]
    assert delivery_states(settings) == [(mail.validity, 10_003, "delivered")]


@pytest.mark.asyncio
async def test_temporary_timeout_recovers_without_logging_provider_response(monkeypatch, relay_settings, caplog):
    mail = Mailbox()
    mail.install(monkeypatch)
    relay = email_relay.EmailRelay(relay_settings, Telegram())
    mail.fail_connect_once = True
    await relay.poll_once()
    assert relay.health == "degraded"
    await relay.poll_once()
    assert relay.health == "ok"
    assert "synthetic@example.test" not in caplog.text


@pytest.mark.asyncio
async def test_retry_explicit_rejection_and_keep_uncertain_after_restart(monkeypatch, relay_settings):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(relay_settings, telegram)
    await relay.poll_once()
    mail.add()
    telegram.text_error = TelegramRejectedError("explicit rejection")
    await relay.poll_once()
    assert delivery_states(relay_settings) == [(71, 10, "retry")]
    telegram.text_error = TelegramTransportError("unknown delivery")
    mail.add()
    await relay.poll_once()
    assert len(telegram.texts) == 3
    assert delivery_states(relay_settings) == [(71, 10, "uncertain"), (71, 11, "uncertain")]
    telegram.text_error = None
    await email_relay.EmailRelay(relay_settings, telegram).poll_once()
    assert len(telegram.texts) == 3


@pytest.mark.asyncio
async def test_interrupted_claim_is_quarantined(monkeypatch, relay_settings):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(relay_settings, telegram)
    await relay.poll_once()
    uid = mail.add()
    assert relay._state.claim(mail.validity, uid)
    await email_relay.EmailRelay(relay_settings, telegram).poll_once()
    assert telegram.texts == []
    assert delivery_states(relay_settings) == [(71, uid, "uncertain")]


def mime_message():
    message = EmailMessage()
    message["Subject"] = "Русские заголовки"
    message["From"] = "Синтетический автор <sender@example.test>"
    message.set_content(
        '<head><style>hidden</style></head><p>Письмо &amp; текст</p><script>hidden</script>'
        '<img src="https://invalid.example/pixel"><p>😀</p>',
        subtype="html",
    )
    message.add_attachment("Пример", filename="../данные.txt")
    message.add_attachment("large" * 100, filename="big.txt")
    message.add_attachment(b"%PDF-1.6", maintype="application", subtype="pdf", filename="other.pdf")
    return message.as_bytes(policy=SMTP)


def test_html_unicode_and_attachment_bounds():
    raw = mime_message()
    text, attachments = email_relay._email_message(raw, attachment_limit=64)
    assert "Subject: Русские заголовки" in text
    assert "Синтетический автор" in text
    assert "Письмо & текст" in text and "😀" in text
    assert "hidden" not in text and "https://" not in text
    assert attachments == [("данные.txt", "Пример\r\n".encode())]
    assert email_relay._email_message(raw, attachment_limit=0)[1] == []


def test_mime_prefers_plain_text_and_truncates_long_unicode():
    message = EmailMessage()
    message.set_content("😀" * 5000)
    message.add_alternative("<p>Alternative</p>", subtype="html")
    text, attachments = email_relay._email_message(message.as_bytes(policy=SMTP), attachment_limit=0)
    assert len(text.encode("utf-16-le")) <= 8000
    assert text.endswith("[Text truncated. See the original in the mailbox.]")
    assert "Alternative" not in text
    assert attachments == []


@pytest.mark.asyncio
async def test_partial_delivery_is_never_retried(monkeypatch, relay_settings):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    telegram.document_error = TelegramRejectedError("explicit rejection after text delivery")
    settings = replace(relay_settings, email_forward_attachments=True, email_max_attachment_bytes=64)
    relay = email_relay.EmailRelay(settings, telegram)
    await relay.poll_once()
    uid = mail.add(mime_message())
    await relay.poll_once()
    await email_relay.EmailRelay(settings, telegram).poll_once()
    assert delivery_states(settings) == [(mail.validity, uid, "uncertain")]
    assert len(telegram.texts) == 1
    assert telegram.documents == [("данные.txt", "Пример\r\n".encode(), 217)]


@pytest.mark.asyncio
async def test_message_fetch_size_is_handled(monkeypatch, relay_settings):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(replace(relay_settings, email_max_message_bytes=20), telegram)
    await relay.poll_once()
    mail.add()
    await relay.poll_once()
    assert telegram.texts == [("New email exceeds the forwarding size limit. See the original in the mailbox.", 217)]


@pytest.mark.asyncio
async def test_malformed_mime_leaves_a_safe_notification(monkeypatch, relay_settings, caplog):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(relay_settings, telegram)
    await relay.poll_once()
    uid = mail.add()

    def malformed_message(*args, **kwargs):
        raise HeaderParseError("private malformed header")

    monkeypatch.setattr(email_relay, "_email_message", malformed_message)
    await relay.poll_once()
    assert telegram.texts == [("New email could not be decoded. See the original in the mailbox.", 217)]
    assert delivery_states(relay_settings) == [(mail.validity, uid, "delivered")]
    assert "private malformed header" not in caplog.text


def test_fetch_matches_wire_shaped_literals_before_or_after_uid():
    mail = Mailbox()
    matches = [
        [b"6 (UID 9 FLAGS (\\Seen))", (b"7 (UID 10 BODY[]<0> {3}", b"abc"), b")"],
        [(b"7 (BODY[]<0> {3}", b"abc"), b" UID 10)"],
    ]
    for data in matches:
        mail.uid = lambda *args: ("OK", data)
        assert email_relay._fetch(mail, 10, 3) == b"abc"


@pytest.mark.parametrize("data", [
    [(b"7 (UID 55 BODY[]<0> {1}", b"x"), b")"],
    [(b"7 (UID 10 BODY[]<1> {1}", b"x"), b")"],
    [(b"7 (UID 10 BODY[]<0> {5}", b"abcde"), b")"],
    [(b"7 (UID 10 BODY[]<0> {3}", b"a"), b")"],
    [(b"7 (UID 10 BODY[]<0> {1}", b"x"), b")", (b"7 (UID 10 BODY[]<0> {1}", b"x"), b")"],
    [(b"7 (BODY[]<0> {1}", b"x"), b")", b"8 (UID 10 FLAGS (\\Seen))"],
])
def test_fetch_rejects_mismatched_truncated_or_ambiguous_literals(data):
    mail = Mailbox()
    mail.uid = lambda *args: ("OK", data)
    with pytest.raises(imaplib.IMAP4.error, match="IMAP fetch"):
        email_relay._fetch(mail, 10, 3)


def test_verified_tls_bounded_literals_and_safe_credentials(monkeypatch):
    seen = {}

    def init(self, host, port, *, ssl_context, timeout):
        seen.update(host=host, port=port, ssl_context=ssl_context, timeout=timeout)

    monkeypatch.setattr(imaplib.IMAP4_SSL, "__init__", init)
    imap = email_relay._BoundedIMAP("imap.example.test", 993, timeout=2, max_literal=128)
    assert seen["ssl_context"].check_hostname
    assert seen["ssl_context"].verify_mode == ssl.CERT_REQUIRED
    with pytest.raises(imaplib.IMAP4.abort, match="literal exceeds"):
        imap.read(129)
    with pytest.raises(imaplib.IMAP4.error, match="IMAP argument"):
        email_relay._quote_imap("unknown\r\nNOOP")


@pytest.mark.asyncio
async def test_cancellation_drains_blocking_imap_before_run_exits(monkeypatch, relay_settings):
    mail = Mailbox()
    mail.install(monkeypatch)
    relay = email_relay.EmailRelay(relay_settings, Telegram())
    opened = threading.Event()
    release = threading.Event()
    connect = relay._connect

    def blocked_connect():
        opened.set()
        assert release.wait(5)
        return connect()

    monkeypatch.setattr(relay, "_connect", blocked_connect)
    task = asyncio.create_task(relay.run())
    try:
        assert await asyncio.to_thread(opened.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert ("SHUTDOWN",) in mail.commands
    assert relay.health == "stopped"
