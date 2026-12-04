import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from aiogram.enums import ChatType

from tg_contact_relay import health
from tg_contact_relay.health import RuntimeHealth, sd_notify
from tg_contact_relay.commands import register_commands, available
from tg_contact_relay.relay import TelegramRelay
from tests.test_relay import FakeBot, FakeMessage, settings


def build(tmp_path):
    c = replace(settings(tmp_path / 'state.sqlite3'), telegram_system_topic_id=99, telegram_email_topic_id=98)
    return TelegramRelay(c, bot=FakeBot())


@pytest.mark.asyncio
@pytest.mark.parametrize('language,text', [('ru', '✅ Бот работает.'), ('en', '✅ Bot is running.'), ('de', '✅ Bot is running.')])
async def test_ping_does_not_create_topic_or_consume_message_quota(tmp_path, language, text):
    relay = build(tmp_path)
    message = FakeMessage(chat_id=9, user_id=9, message_id=1, text='/ping')
    message.from_user.language_code = language
    await relay._handle_message(message)
    assert message.answers == [text] and relay.store.get_dialog(9) is None and not relay.bot.calls
    for i in range(20):
        await relay._handle_message(message)
    assert len(message.answers) == 10
    normal = FakeMessage(chat_id=9, user_id=9, message_id=2, text='Real inquiry')
    await relay._handle_message(normal)
    assert any(n == 'copy_message' for n, _ in relay.bot.calls)
    await relay.stop()


@pytest.mark.asyncio
async def test_help_and_health_authorization_and_context(tmp_path):
    relay = build(tmp_path)
    for topic in [99, 98, 700]:
        admin = FakeMessage(chat_id=-1001, user_id=42, message_id=1, text='/help', thread_id=topic, chat_type=ChatType.SUPERGROUP)
        await relay._handle_message(admin)
        assert '/health' in admin.answers[-1] and '/ban' in admin.answers[-1] and 'dialog topic only' in admin.answers[-1]
        admin.text = '/health'
        await relay._handle_message(admin)
        assert 'SQLite' in admin.answers[-1] and 'Version:' in admin.answers[-1]
        assert 'test-secret' not in admin.answers[-1] and '123:ABC' not in admin.answers[-1]
        admin.text = '/ban'
        await relay._handle_message(admin)
        assert 'unavailable here' in admin.answers[-1]
    for chat_id, user_id, chat_type in [(9, 9, ChatType.PRIVATE), (-1001, 7, ChatType.SUPERGROUP)]:
        message = FakeMessage(chat_id=chat_id, user_id=user_id, message_id=1, text='/health', thread_id=99, chat_type=chat_type)
        await relay._handle_message(message)
        assert not any('SQLite' in answer for answer in message.answers)
    user = FakeMessage(chat_id=10, user_id=10, message_id=1, text='/help')
    await relay._handle_message(user)
    assert all('/' + name in user.answers[0] for name in ['start', 'help', 'ping'])
    assert '/ban' not in user.answers[0] and '/health' not in user.answers[0]
    assert not relay.bot.calls
    await relay.stop()


@pytest.mark.asyncio
async def test_menu_and_help_registry_have_same_commands(tmp_path):
    relay = build(tmp_path)
    calls = []
    async def set_commands(**kwargs):
        calls.append(kwargs)
    relay.bot.set_my_commands = set_commands
    await register_commands(relay.bot, relay.settings, relay.locales)
    assert len(calls) == 9
    for call in calls:
        admin = call['scope'].type == 'chat_member'
        expected = [c.name for c in available(relay.settings, admin) if not admin or c.name != 'start']
        assert [c.command for c in call['commands']] == expected
        assert call['language_code'] in {'', 'en', 'ru'}
    await relay.stop()


def test_stale_worker_and_external_failure_are_different(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(health, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    c = replace(settings(tmp_path / 'state.sqlite3'), email_enabled=True)
    state = RuntimeHealth(c)
    state.progress('telegram', success=True, poll=True)
    state.progress('email', success=True, poll=True)
    assert state.live and state.ready
    now[0] = 50
    state.progress('telegram', success=False)
    state.progress('email', success=False)
    assert state.live and not state.ready
    assert state.telegram.last_poll == 0
    now[0] = 200
    assert not state.live and state.state('telegram') == 'stale'
    state.progress('telegram', success=True, poll=True)
    state.progress('email', success=True, poll=True)
    assert state.ready
    state.database_ok = False
    assert not state.live and not state.ready


@pytest.mark.asyncio
async def test_watchdog_stops_for_stale_progress_but_not_network_outage(tmp_path, monkeypatch):
    c = settings(tmp_path / 'state.sqlite3')
    state = RuntimeHealth(c)
    state.progress('telegram', success=False)
    monkeypatch.setenv('WATCHDOG_USEC', '3000000')
    monkeypatch.delenv('WATCHDOG_PID', raising=False)
    monkeypatch.setattr(state, '_database_check', lambda: True)
    signals = []
    monkeypatch.setattr(health, 'sd_notify', signals.append)
    sleeps = 0
    async def sleep(seconds):
        nonlocal sleeps
        sleeps += 1
        if sleeps == 1:
            state.telegram.updated -= 10000
        else:
            state.stopping = True
    monkeypatch.setattr(health.asyncio, 'sleep', sleep)
    await state.monitor()
    assert signals == ['READY=1', 'WATCHDOG=1']


def test_notify_socket_is_optional(monkeypatch):
    monkeypatch.delenv('NOTIFY_SOCKET', raising=False)
    assert sd_notify('READY=1') is False


@pytest.mark.asyncio
async def test_runtime_monitor_failure_requests_controlled_exit(tmp_path, monkeypatch, caplog):
    from tg_contact_relay.main import create_app
    async def broken(self, notify=None):
        raise RuntimeError('private monitor diagnostic must not leak')
    monkeypatch.setattr(RuntimeHealth, 'monitor', broken)
    stopped = []
    c = replace(settings(tmp_path / 'state.sqlite3'), telegram_polling_enabled=False)
    app = create_app(c, on_polling_failure=lambda: stopped.append(True))
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        assert stopped == [True] and not app.state.runtime_health.live
    assert 'private monitor diagnostic' not in caplog.text


@pytest.mark.asyncio
async def test_empty_successful_long_poll_updates_last_poll(tmp_path):
    relay = build(tmp_path)
    async def updates(**kwargs):
        relay._stopped.set()
        return []
    relay.bot.get_updates = updates
    await relay.run(validated=True)
    assert relay.diagnostics.telegram.last_poll is not None
    assert relay.diagnostics.state('telegram') == 'ok'
    await relay.stop()


@pytest.mark.asyncio
async def test_system_alerts_only_on_sustained_failure_and_recovery(tmp_path, monkeypatch, caplog):
    now = [0.0]
    monkeypatch.setattr(health, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.delenv('WATCHDOG_USEC', raising=False)
    state = RuntimeHealth(settings(tmp_path / 'state.sqlite3'))
    monkeypatch.setattr(state, '_database_check', lambda: True)
    notices = []
    ticks = [0]
    async def notice(key):
        notices.append(key)
        if key == 'system_started':
            raise OSError('private diagnostic must not leak')
    async def sleep(seconds):
        ticks[0] += 1
        now[0] += 70
        state.progress('telegram', success=ticks[0] >= 3, poll=ticks[0] >= 3)
        if ticks[0] == 4:
            state.stopping = True
    monkeypatch.setattr(health.asyncio, 'sleep', sleep)
    await state.monitor(notice)
    assert notices == ['system_started', 'system_degraded', 'system_recovered']
    assert 'private diagnostic' not in caplog.text
