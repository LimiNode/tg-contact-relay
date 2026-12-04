from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
import yaml
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import DeleteMessage

from tg_contact_relay import relay as module
from tg_contact_relay.config import Settings
from tg_contact_relay.locales import Locales
from tg_contact_relay.relay import TelegramRelay
from tests.test_relay import FakeBot, FakeMessage


class Bot(FakeBot):
    failure = None
    throttled = None

    async def edit_message_text(self, **kwargs):
        self.calls.append(('edit', kwargs))
        self.fail('edit')

    async def delete_message(self, **kwargs):
        self.calls.append(('delete', kwargs))
        self.fail('delete')

    def fail(self, operation):
        method = DeleteMessage(chat_id=9, message_id=900)
        if self.failure == operation:
            raise TelegramBadRequest(method=method, message='private diagnostic must not be logged')
        if self.throttled == operation:
            self.throttled = None
            raise TelegramRetryAfter(method=method, message='limited', retry_after=20)


class Message(FakeMessage):
    failure = False

    def __init__(self, number=10, language='en'):
        super().__init__(chat_id=9, user_id=9, message_id=number, text='Synthetic message')
        self.from_user.language_code = language

    async def answer(self, text):
        if self.failure:
            raise OSError('private diagnostic must not be logged')
        self.answers.append(text)
        return SimpleNamespace(message_id=900 + self.message_id)


def build(tmp_path, **options):
    config = replace(Settings(), database_path=str(tmp_path / 'relay.sqlite3'), telegram_admin_chat_id='-1001', **options)
    bot = Bot()
    relay = TelegramRelay(config, bot=bot)
    dialog = relay.store.create_dialog(9, 701)
    return relay, bot, dialog


@pytest.fixture
def clock(monkeypatch):
    now = [0.0]
    real_sleep = asyncio.sleep
    async def sleep(seconds):
        now[0] += seconds
        await real_sleep(0)
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(module.asyncio, 'sleep', sleep)
    return now


@pytest.mark.asyncio
@pytest.mark.parametrize('language,text', [
    ('ru', '✅ Сообщение отправлено.'), ('ru-RU', '✅ Сообщение отправлено.'),
    ('en', '✅ Message sent.'), ('de', '✅ Message sent.'), (None, '✅ Message sent.'),
])
async def test_default_ack_is_localized_and_stays_in_history(tmp_path, language, text):
    relay, bot, dialog = build(tmp_path)
    message = Message(language=language)
    await relay._deliver(message, dialog, admin=False)
    assert message.answers == [text]
    assert not relay._ack_tasks
    assert not any(name in {'edit', 'delete'} for name, _ in bot.calls)
    assert relay.store.delivery_records(state='delivered') == [(9, 10, -1001, 'delivered')]
    await relay.stop()


@pytest.mark.asyncio
async def test_unknown_language_uses_configured_default(tmp_path):
    relay, _, dialog = build(tmp_path, default_language='ru')
    message = Message(language='de')
    await relay._deliver(message, dialog, admin=False)
    assert message.answers == ['✅ Сообщение отправлено.']
    await relay.stop()


@pytest.mark.asyncio
async def test_ack_can_be_disabled_without_changing_delivery(tmp_path):
    relay, _, dialog = build(tmp_path, delivery_ack_enabled=False, delivery_ack_delete_after_seconds=10)
    message = Message()
    await relay._deliver(message, dialog, admin=False)
    assert message.answers == [] and not relay._ack_tasks
    assert relay.store.delivery_records(state='delivered') == [(9, 10, -1001, 'delivered')]
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('countdown', [False, True])
async def test_timer_deletes_only_returned_ack_without_waiting_in_delivery(tmp_path, clock, countdown):
    relay, bot, dialog = build(tmp_path, delivery_ack_delete_after_seconds=10, delivery_ack_countdown=countdown)
    message = Message(language='ru')
    await relay._deliver(message, dialog, admin=False)
    assert clock[0] == 0  # delivery did not wait for the notification timer
    await asyncio.gather(*relay._ack_tasks)
    edits = [kw for name, kw in bot.calls if name == 'edit']
    assert [kw['text'].splitlines()[-1] for kw in edits] == (
        [f'Удаление через {n} сек.' for n in [8, 6, 4, 2]] if countdown else []
    )
    assert [(name, kw) for name, kw in bot.calls if name == 'delete'] == [
        ('delete', {'chat_id': 9, 'message_id': 910})
    ]
    assert all(kw['chat_id'] == 9 and kw['message_id'] == 910 for kw in edits)
    assert clock[0] == 10
    assert not relay._ack_tasks
    await relay.stop()


@pytest.mark.asyncio
async def test_zero_disables_deletion_even_if_countdown_is_enabled(tmp_path):
    relay, _, dialog = build(tmp_path, delivery_ack_countdown=True)
    message = Message()
    await relay._deliver(message, dialog, admin=False)
    assert message.answers == ['✅ Message sent.'] and not relay._ack_tasks
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['send', 'edit', 'delete'])
async def test_notification_errors_do_not_downgrade_or_replay_delivery(tmp_path, clock, caplog, failure):
    relay, bot, dialog = build(tmp_path, delivery_ack_delete_after_seconds=10, delivery_ack_countdown=True)
    message = Message()
    message.failure = failure == 'send'
    bot.failure = failure
    await relay._deliver(message, dialog, admin=False)
    await asyncio.gather(*relay._ack_tasks)
    assert relay.store.delivery_records(state='delivered') == [(9, 10, -1001, 'delivered')]
    await relay._deliver(message, dialog, admin=False)
    assert len([n for n, _ in bot.calls if n == 'copy_message']) == 1
    assert 'private diagnostic' not in caplog.text
    if failure == 'edit':
        assert any(n == 'delete' for n, _ in bot.calls)
    await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('operation,when', [('edit', 22), ('delete', 30)])
async def test_api_backoff_is_respected_in_background(tmp_path, clock, operation, when):
    relay, bot, dialog = build(tmp_path, delivery_ack_delete_after_seconds=10, delivery_ack_countdown=True)
    bot.throttled = operation
    await relay._deliver(Message(), dialog, admin=False)
    await asyncio.gather(*relay._ack_tasks)
    assert clock[0] == when
    assert relay.store.delivery_records(state='delivered') == [(9, 10, -1001, 'delivered')]
    await relay.stop()


@pytest.mark.asyncio
async def test_shutdown_cancels_timers_and_capacity_never_blocks_delivery(tmp_path, monkeypatch):
    relay, bot, dialog = build(tmp_path, delivery_ack_delete_after_seconds=10, queue_limit=1)
    started = asyncio.Event()
    async def sleep(seconds):
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(module.asyncio, 'sleep', sleep)
    first, second = Message(), Message(11)
    await relay._deliver(first, dialog, admin=False)
    await started.wait()
    tasks = list(relay._ack_tasks)
    await relay._deliver(second, dialog, admin=False)
    assert first.answers and not second.answers
    assert len([n for n, _ in bot.calls if n == 'copy_message']) == 2
    await relay.stop()
    assert all(task.cancelled() for task in tasks) and not relay._ack_tasks
    assert not any(n == 'delete' for n, _ in bot.calls)


def test_legacy_locales_keep_custom_delivery_text_with_countdown_fallback(tmp_path):
    source = Settings().locales_dir
    from pathlib import Path
    for language in ['ru', 'en']:
        data = yaml.safe_load((Path(source) / f'{language}.yaml').read_text(encoding='utf-8'))
        data.pop('delivered_countdown')
        data['delivered'] = 'Custom acknowledgement'
        (tmp_path / f'{language}.yaml').write_text(yaml.safe_dump(data), encoding='utf-8')
    locales = Locales(tmp_path, ('ru', 'en'), 'en')
    assert locales.get('delivered', 'ru') == 'Custom acknowledgement'
    assert locales.get('delivered_countdown', 'ru', seconds=8) == 'Удаление через 8 сек.'
    assert locales.get('delivered_countdown', 'de', seconds=8) == 'Deleting in 8 sec.'
