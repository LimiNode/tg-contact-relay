"""Synthetic faults only: never connect to IMAP or Telegram."""
import asyncio
import imaplib
import logging
import socket
import sqlite3
import ssl
from dataclasses import replace
from email.errors import HeaderParseError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.test_email_relay import (MAIL, Mailbox, Telegram, delivery_states,
                                    mime_message, relay_settings)
from tg_contact_relay import email_relay
from tg_contact_relay.telegram import TelegramRejectedError, TelegramTransportError

SECRET = 'private@example.test password=SECRET_TOKEN https://imap.invalid/?token=PRIVATE UID=424242 From: PRIVATE_HEADER PRIVATE_BODY'


def assert_private_logs(caplog):
    for value in ('private@example.test', 'SECRET_TOKEN', 'https://', 'PRIVATE', '424242', 'inbox@example.test', 'synthetic-key', 'Sender', 'Body'):
        assert value not in caplog.text
    for record in caplog.records:
        if record.name == email_relay.__name__:
            assert record.exc_info is None
            assert record.stack_info is None


@pytest.mark.parametrize(('error', 'category'), [
    (sqlite3.OperationalError(SECRET), 'sqlite'), (ssl.SSLError(SECRET), 'tls'),
    (socket.gaierror(SECRET), 'dns'), (TimeoutError(SECRET), 'timeout'),
    (ConnectionRefusedError(SECRET), 'tcp'), (imaplib.IMAP4.abort(SECRET), 'imap'),
    (TelegramRejectedError(SECRET), 'telegram_rejected'),
    (TelegramTransportError(SECRET), 'telegram_transport'), (OSError(SECRET), 'io'),
    (HeaderParseError(SECRET), 'mime'), (email_relay.MimeLimitError(SECRET), 'mime_limit'),
    (RuntimeError(SECRET), 'processing'),
])
def test_categories_are_fixed_without_rendering_exception(error, category):
    assert email_relay._failure_category(error) == category


@pytest.mark.asyncio
@pytest.mark.parametrize(('error', 'category'), [
    (socket.gaierror(SECRET), 'dns'), (TimeoutError(SECRET), 'timeout'),
    (ConnectionRefusedError(SECRET), 'tcp'),
])
async def test_connect_failure_logs_category_without_provider_details(monkeypatch, relay_settings, caplog, error, category):
    relay = email_relay.EmailRelay(replace(relay_settings, email_enabled=True, telegram_polling_enabled=False), Telegram())
    monkeypatch.setattr(email_relay, '_BoundedIMAP', Mock(side_effect=error))
    await relay.poll_once()
    assert relay.health == 'degraded'
    assert f'stage=connect category={category}' in caplog.text
    assert 'consecutive_failures=1 degraded_seconds=0' in caplog.text
    assert not relay.diagnostics.ready
    assert_private_logs(caplog)


@pytest.mark.parametrize('which', ['tcp', 'tls'])
def test_tcp_tls_stages_use_verified_context_and_close_failed_tls_socket(monkeypatch, relay_settings, caplog, which):
    relay = email_relay.EmailRelay(relay_settings, Telegram())
    imap = email_relay._BoundedIMAP.__new__(email_relay._BoundedIMAP)
    imap.host = 'imap.example.test'
    imap._operation = relay._operation
    raw, secured = Mock(), Mock()
    create = Mock(return_value=raw, side_effect=TimeoutError(SECRET) if which == 'tcp' else None)
    monkeypatch.setattr(imaplib.IMAP4, '_create_socket', create)
    imap.ssl_context = Mock()
    imap.ssl_context.wrap_socket.side_effect = ssl.SSLError(SECRET) if which == 'tls' else None
    imap.ssl_context.wrap_socket.return_value = secured
    with pytest.raises(OSError):
        with relay._operation('connect'):
            imap._create_socket(10)
    expected = 'stage=connect category=timeout' if which == 'tcp' else 'stage=tls category=tls'
    records = [r for r in caplog.records if 'Email operation failed' in r.getMessage()]
    assert len(records) == 1
    assert expected in records[0].getMessage()
    if which == 'tls':
        raw.close.assert_called_once()
        imap.ssl_context.wrap_socket.assert_called_once_with(raw, server_hostname='imap.example.test')
    else:
        imap.ssl_context.wrap_socket.assert_not_called()
    assert_private_logs(caplog)


def test_socket_success_preserves_tls_wrapper_and_sni(monkeypatch, relay_settings):
    relay = email_relay.EmailRelay(relay_settings, Telegram())
    imap = email_relay._BoundedIMAP.__new__(email_relay._BoundedIMAP)
    imap.host = 'imap.example.test'
    imap._operation = relay._operation
    raw, secured = Mock(), Mock()
    monkeypatch.setattr(imaplib.IMAP4, '_create_socket', lambda instance, timeout: raw)
    imap.ssl_context = Mock()
    imap.ssl_context.wrap_socket.return_value = secured
    assert imap._create_socket(10) is secured
    raw.close.assert_not_called()
    imap.ssl_context.wrap_socket.assert_called_once_with(raw, server_hostname='imap.example.test')
    assert relay._poll_fault is None


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['login', 'select', 'metadata', 'search', 'fetch', 'mark_read', 'close'])
async def test_imap_operation_fault_recovers_without_replaying_delivered_mail(monkeypatch, relay_settings, caplog, stage):
    mail = Mailbox()
    mail.install(monkeypatch)
    settings = replace(relay_settings, email_mark_as_read=True)
    telegram = Telegram()
    relay = email_relay.EmailRelay(settings, telegram)
    await relay.poll_once()
    uid = mail.add()
    caplog.clear()
    original_uid = mail.uid
    def fail_uid(command, *args):
        if (stage, command) in {('search', 'SEARCH'), ('fetch', 'FETCH'), ('mark_read', 'STORE')}:
            raise imaplib.IMAP4.error(SECRET)
        return original_uid(command, *args)
    with monkeypatch.context() as patch:
        patch.setattr(mail, 'uid', fail_uid)
        if stage in {'login', 'select'}:
            # NO is not sufficient evidence to diagnose an incorrect password.
            patch.setattr(mail, stage, lambda *args, **kwargs: ('NO', [SECRET.encode()]))
        if stage == 'metadata':
            patch.setattr(mail, 'response', lambda *args: ('UIDVALIDITY', [SECRET.encode()]))
        if stage == 'close':
            patch.setattr(mail, 'shutdown', Mock(side_effect=OSError(SECRET)))
        await relay.poll_once()
    expected_stage = 'select' if stage == 'metadata' else stage
    expected_category = 'io' if stage == 'close' else 'imap'
    assert f'stage={expected_stage} category={expected_category}' in caplog.text
    assert 'category=auth' not in caplog.text
    assert relay.health == 'degraded'
    assert relay._failed_polls == 1
    if stage in {'mark_read', 'close'}:
        assert delivery_states(settings) == [(mail.validity, uid, 'delivered')]
    await relay.poll_once()
    assert relay.health == 'ok'
    assert relay._failed_polls == 0
    assert len(telegram.texts) == 1
    assert delivery_states(settings) == [(mail.validity, uid, 'delivered')]
    assert_private_logs(caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['_make_state', 'prepare', 'retries', 'claim', 'finish', 'skip_missing'])
async def test_sqlite_fault_is_not_labelled_imap_and_claims_stay_safe(monkeypatch, relay_settings, caplog, method):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(relay_settings, telegram)
    if method != '_make_state': await relay.poll_once()
    uid = mail.add()
    with monkeypatch.context() as patch:
        patch.setattr(relay if method == '_make_state' else relay._state, method,
                      Mock(side_effect=sqlite3.OperationalError(SECRET)))
        await relay.poll_once()
    assert relay.health == 'degraded'
    assert 'stage=state category=sqlite' in caplog.text
    assert 'stage=state category=imap' not in caplog.text
    assert_private_logs(caplog)
    # A state.finish failure after confirmed delivery stays pending until the
    # established prepare() quarantine; it must never replay automatically.
    if method == 'finish':
        assert len(telegram.texts) == 1
        assert delivery_states(relay_settings) == [(71, uid, 'pending')]
        await relay.poll_once()
        assert delivery_states(relay_settings) == [(71, uid, 'uncertain')]
        assert len(telegram.texts) == 1
    else:
        await relay.poll_once()
        assert relay.health == 'ok'


@pytest.mark.asyncio
@pytest.mark.parametrize(('error', 'expected', 'state'), [
    (TelegramRejectedError(SECRET), 'telegram_rejected', 'retry'),
    (TelegramTransportError(SECRET), 'telegram_transport', 'uncertain'),
])
async def test_telegram_failure_is_separate_from_imap_and_preserves_delivery_semantics(monkeypatch, relay_settings, caplog, error, expected, state):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(relay_settings, telegram)
    await relay.poll_once()
    uid = mail.add()
    telegram.text_error = error
    await relay.poll_once()
    assert relay.health == 'degraded'
    assert delivery_states(relay_settings) == [(71, uid, state)]
    assert f'stage=delivery category={expected}' in caplog.text
    assert 'stage=delivery category=imap' not in caplog.text
    assert relay.diagnostics.email.last_poll is not None
    assert relay.diagnostics.email.state == 'degraded'
    telegram.text_error = None
    await relay.poll_once()
    assert relay.health == 'ok'
    assert len(telegram.texts) == (2 if state == 'retry' else 1)
    assert_private_logs(caplog)


@pytest.mark.asyncio
async def test_attachment_failure_after_text_confirmation_remains_uncertain(monkeypatch, relay_settings, caplog):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(replace(relay_settings, email_forward_attachments=True), telegram)
    await relay.poll_once()
    uid = mail.add(mime_message())
    telegram.document_error = TelegramRejectedError(SECRET)
    await relay.poll_once()
    assert delivery_states(relay_settings) == [(71, uid, 'uncertain')]
    assert 'stage=delivery category=telegram_rejected' in caplog.text
    telegram.document_error = None
    await relay.poll_once()
    assert len(telegram.texts) == 1
    assert_private_logs(caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize(('error', 'category'), [
    (email_relay.MimeLimitError(SECRET), 'mime_limit'), (HeaderParseError(SECRET), 'mime'),
    (ValueError(SECRET), 'processing'),
])
async def test_decode_fallback_is_observable_but_keeps_existing_safe_delivery(monkeypatch, relay_settings, caplog, error, category):
    mail = Mailbox()
    mail.install(monkeypatch)
    telegram = Telegram()
    relay = email_relay.EmailRelay(relay_settings, telegram)
    await relay.poll_once()
    uid = mail.add()
    monkeypatch.setattr(email_relay, '_email_message', Mock(side_effect=error))
    await relay.poll_once()
    assert f'Email processing fallback stage=decode category={category}' in caplog.text
    assert relay.health == 'ok'
    assert relay._failed_polls == 0
    assert delivery_states(relay_settings) == [(71, uid, 'delivered')]
    assert len(telegram.texts) == 1
    assert_private_logs(caplog)


@pytest.mark.asyncio
async def test_consecutive_failures_monotonic_duration_recovery_and_reset(monkeypatch, relay_settings, caplog):
    import time
    clock = [100.0]
    monkeypatch.setattr(email_relay, 'time', SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    caplog.set_level(logging.INFO, logger=email_relay.__name__)
    mail = Mailbox()
    mail.install(monkeypatch)
    relay = email_relay.EmailRelay(relay_settings, Telegram())
    for value in (100.0, 160.0, 225.0):
        clock[0] = value
        mail.fail_connect_once = True
        await relay.poll_once()
    assert relay._failed_polls == 3
    assert 'consecutive_failures=3 degraded_seconds=125' in caplog.text
    clock[0] = 230.0
    await relay.poll_once()
    assert 'Email polling recovered consecutive_failures=3 degraded_seconds=130' in caplog.text
    assert relay._failed_polls == 0 and relay._degraded_since is None
    assert relay.diagnostics.email.state == 'ok'
    clock[0] = 240.0
    mail.fail_connect_once = True
    await relay.poll_once()
    assert relay._failed_polls == 1
    assert 'consecutive_failures=1 degraded_seconds=0' in caplog.text
    assert_private_logs(caplog)


@pytest.mark.asyncio
async def test_cleanup_error_does_not_replace_primary_failure_in_poll_summary(monkeypatch, relay_settings, caplog):
    mail = Mailbox()
    mail.install(monkeypatch)
    relay = email_relay.EmailRelay(relay_settings, Telegram())
    monkeypatch.setattr(mail, 'login', Mock(side_effect=imaplib.IMAP4.error(SECRET)))
    monkeypatch.setattr(mail, 'shutdown', Mock(side_effect=OSError(SECRET)))
    await relay.poll_once()
    assert 'stage=login category=imap' in caplog.text
    assert 'stage=close category=io' in caplog.text
    assert 'Email poll degraded stage=login category=imap' in caplog.text
    assert_private_logs(caplog)


@pytest.mark.asyncio
async def test_cancellation_is_not_logged_or_counted_as_a_failed_poll(monkeypatch, relay_settings, caplog):
    relay = email_relay.EmailRelay(relay_settings, Telegram())
    async def cancel():
        with relay._operation('search'):
            raise asyncio.CancelledError()
    monkeypatch.setattr(relay, '_poll', cancel)
    with pytest.raises(asyncio.CancelledError): await relay.poll_once()
    assert relay._failed_polls == 0
    assert caplog.text == ''

@pytest.mark.asyncio
async def test_unexpected_error_is_classified_without_stringifying_or_swallowing(monkeypatch, relay_settings, caplog):
    class PrivateError(Exception):
        def __str__(self):
            pytest.fail('diagnostics rendered private exception text')
    mail = Mailbox()
    mail.install(monkeypatch)
    relay = email_relay.EmailRelay(relay_settings, Telegram())
    await relay.poll_once()
    mail.add()
    monkeypatch.setattr(email_relay, '_fetch', Mock(side_effect=PrivateError()))
    with pytest.raises(PrivateError): await relay.poll_once()
    assert 'stage=fetch category=processing' in caplog.text
    assert relay._failed_polls == 0
    assert_private_logs(caplog)
