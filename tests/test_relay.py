from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
import pytest

from aiogram.enums import ChatType

from tg_contact_relay.config import Settings
from tg_contact_relay.relay import TelegramRelay, AlbumDeliveryIncomplete
from tg_contact_relay.storage import ConversationStore


class FakeBot:
    def __init__(self):
        self.next_topic = 700
        self.next_message = 100
        self.calls = []
        self.album_result = None
        self.session = SimpleNamespace(close=self._close)

    async def _close(self):
        return None

    async def create_forum_topic(self, **kwargs):
        self.calls.append(("create_forum_topic", kwargs))
        self.next_topic += 1
        return SimpleNamespace(message_thread_id=self.next_topic)

    async def send_message(self, **kwargs):
        self.calls.append(("send_message", kwargs))
        return SimpleNamespace(message_id=self.next_message)

    async def copy_message(self, **kwargs):
        self.calls.append(("copy_message", kwargs))
        self.next_message += 1
        return SimpleNamespace(message_id=self.next_message)

    async def copy_messages(self, **kwargs):
        self.calls.append(("copy_messages", kwargs))
        count = len(kwargs["message_ids"]) if self.album_result is None else self.album_result
        self.next_message += count
        return [SimpleNamespace(message_id=self.next_message - count + index + 1) for index in range(count)]

    async def reopen_forum_topic(self, **kwargs):
        self.calls.append(("reopen_forum_topic", kwargs))

    async def close_forum_topic(self, **kwargs):
        self.calls.append(("close_forum_topic", kwargs))


class FakeMessage:
    def __init__(self, *, chat_id: int, user_id: int, message_id: int, text: str = "", thread_id: int | None = None, chat_type=ChatType.PRIVATE):
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.from_user = SimpleNamespace(id=user_id, full_name="Alex", is_bot=False)
        self.message_id = message_id
        self.text = text
        self.message_thread_id = thread_id
        self.reply_to_message = None
        self.answers = []

    async def answer(self, text):
        self.answers.append(text)

    async def reply(self, text):
        self.answers.append(text)


def settings(path: Path) -> Settings:
    from dataclasses import replace
    base = Settings.from_env()
    return replace(base, telegram_bot_token="123:ABC", telegram_chat_id="-1001", telegram_admin_chat_id="-1001", telegram_admin_user_ids=(42,), telegram_website_topic_id=700, telegram_polling_enabled=True, turnstile_secret_key="secret", turnstile_expected_hostname="example.test", rate_limit_secret="secret", database_path=str(path), allowed_origins=(), trusted_proxy_ips=(), web_contact_api=True, captcha_enabled=True)


def test_two_way_topic_routing_and_persistent_reply_route(tmp_path):
    bot = FakeBot()
    relay = TelegramRelay(settings(tmp_path / "relay.sqlite3"), bot=bot, store=ConversationStore(tmp_path / "relay.sqlite3"))
    user_start = FakeMessage(chat_id=9, user_id=9, message_id=1, text="/start")
    user_message = FakeMessage(chat_id=9, user_id=9, message_id=2, text="Hello")
    admin_message = FakeMessage(chat_id=-1001, user_id=42, message_id=3, text="Hi back", thread_id=701, chat_type=ChatType.SUPERGROUP)

    async def run():
        await relay._handle_message(user_start)
        await relay._handle_message(user_message)
        dialog = relay.store.get_dialog(9)
        assert dialog is not None
        admin_message.message_thread_id = dialog.thread_id
        await relay._handle_message(admin_message)
        await relay.stop()

    asyncio.run(run())
    copies = [kwargs for name, kwargs in bot.calls if name == "copy_message"]
    assert copies[0]["chat_id"] == -1001 and copies[0]["from_chat_id"] == 9
    assert copies[1]["chat_id"] == 9 and copies[1]["from_chat_id"] == -1001
    assert copies[0]["message_thread_id"] == relay.store.get_dialog(9).thread_id
    assert "message_thread_id" not in copies[1]


def test_album_claim_is_atomic_and_replay_cannot_partially_reserve(tmp_path):
    store = ConversationStore(tmp_path / "relay.sqlite3")

    assert store.claim_deliveries(9, [10, 11, 12], -1001) is True
    assert store.delivery_records() == [
        (9, 10, -1001, "sending"),
        (9, 11, -1001, "sending"),
        (9, 12, -1001, "sending"),
    ]

    # A duplicate/replayed batch must not claim a subset or create a second
    # state transition for the remaining items.
    assert store.claim_deliveries(9, [11, 12, 13], -1001) is False
    assert store.delivery_records() == [
        (9, 10, -1001, "sending"),
        (9, 11, -1001, "sending"),
        (9, 12, -1001, "sending"),
    ]


def test_delivery_state_contract_and_recovery_listing(tmp_path):
    store = ConversationStore(tmp_path / "relay.sqlite3")
    assert store.claim_delivery(9, 10, -1001) is True
    assert store.delivery_state(9, 10, -1001, "uncertain") is True
    assert store.delivery_records(state="uncertain") == [(9, 10, -1001, "uncertain")]
    assert store.delivery_state(9, 10, -1001, "verified_delivered_no_route") is True
    with pytest.raises(ValueError, match="invalid delivery transition"):
        store.delivery_state(9, 10, -1001, "uncertain")
    assert store.claim_delivery(9, 11, -1001) is True
    assert store.delivery_state(9, 11, -1001, "uncertain") is True
    assert store.retry_delivery(9, 11, -1001) is True
    assert store.delivery_records(state="uncertain") == []
    assert store.delivery_state(9, 999, -1001, "delivered") is False
    try:
        store.delivery_state(9, 10, -1001, "retry")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown delivery state was accepted")


def test_partial_album_marks_every_claim_uncertain(tmp_path):
    bot = FakeBot()
    bot.album_result = 1
    store = ConversationStore(tmp_path / "relay.sqlite3")
    relay = TelegramRelay(settings(tmp_path / "relay.sqlite3"), bot=bot, store=store)
    dialog = store.create_dialog(9, 701)
    album = [
        FakeMessage(chat_id=9, user_id=9, message_id=10, text=""),
        FakeMessage(chat_id=9, user_id=9, message_id=11, text=""),
        FakeMessage(chat_id=9, user_id=9, message_id=12, text=""),
    ]

    async def run():
        try:
            await relay._deliver(album[0], dialog, admin=False, album=album)
        except Exception as exc:
            assert isinstance(exc, AlbumDeliveryIncomplete)
        await relay.stop()

    asyncio.run(run())
    assert store.delivery_records(state="uncertain") == [
        (9, 10, -1001, "uncertain"),
        (9, 11, -1001, "uncertain"),
        (9, 12, -1001, "uncertain"),
    ]


def test_transport_failure_is_recorded_as_uncertain(tmp_path):
    class BrokenBot(FakeBot):
        async def copy_message(self, **kwargs):
            raise OSError("connection reset after request")

    store = ConversationStore(tmp_path / "relay.sqlite3")
    relay = TelegramRelay(settings(tmp_path / "relay.sqlite3"), bot=BrokenBot(), store=store)
    dialog = store.create_dialog(9, 701)
    message = FakeMessage(chat_id=9, user_id=9, message_id=10, text="hello")

    async def run():
        try:
            await relay._deliver(message, dialog, admin=False)
        except OSError:
            pass
        await relay.stop()

    asyncio.run(run())
    assert store.delivery_records(state="uncertain") == [(9, 10, -1001, "uncertain")]


def test_verified_delivery_without_route_keeps_dialog_and_omits_reply_context(tmp_path):
    path = tmp_path / "relay.sqlite3"
    store = ConversationStore(path)
    dialog = store.create_dialog(9, 701)
    store.claim_delivery(9, 10, -1001)
    store.delivery_state(9, 10, -1001, "uncertain")
    store.delivery_state(9, 10, -1001, "verified_delivered_no_route")
    bot = FakeBot()
    relay = TelegramRelay(settings(path), bot=bot, store=ConversationStore(path))
    original = FakeMessage(chat_id=9, user_id=9, message_id=10, text="original")
    reply = FakeMessage(chat_id=-1001, user_id=42, message_id=102, text="reply", thread_id=701, chat_type=ChatType.SUPERGROUP)
    reply.reply_to_message = SimpleNamespace(message_id=101)

    async def run():
        await relay._deliver(original, dialog, admin=False)
        await relay._handle_message(reply)
        await relay.stop()

    asyncio.run(run())
    copies = [kwargs for name, kwargs in bot.calls if name == "copy_message"]
    assert len(copies) == 1
    assert copies[0]["chat_id"] == 9
    assert "reply_parameters" not in copies[0]
    assert store.route_for_user_message(9, 10) is None
    assert store.delivery_records(state="verified_delivered_no_route") == [(9, 10, -1001, "verified_delivered_no_route")]
