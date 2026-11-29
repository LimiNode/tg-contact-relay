from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from aiogram.enums import ChatType

from tg_contact_relay.config import Settings
from tg_contact_relay.relay import TelegramRelay
from tg_contact_relay.storage import ConversationStore


class FakeBot:
    def __init__(self):
        self.next_topic = 700
        self.next_message = 100
        self.calls = []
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
