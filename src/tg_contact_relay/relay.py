"""Bounded, sequential polling; Telegram owns media and conversation contents."""
from __future__ import annotations

import asyncio
import logging
import math
import sqlite3
import time
from collections import defaultdict, OrderedDict, deque
from contextlib import suppress, nullcontext
from typing import Any

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramConflictError, TelegramRetryAfter, TelegramNetworkError, TelegramServerError, TelegramForbiddenError, TelegramNotFound, TelegramUnauthorizedError
from aiogram.types import ReplyParameters

from .config import Settings
from .locales import Locales, normalize_language
from .process_lock import ProcessLock
from .storage import ConversationStore, Dialog
from .commands import BY_NAME, help_text
from .health import RuntimeHealth

logger = logging.getLogger(__name__)
SUPPORTED = {"text", "photo", "document", "video", "animation", "voice", "audio", "sticker", "video_note"}
DEFINITE_REJECTIONS = (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound, TelegramUnauthorizedError, TelegramConflictError, TelegramRetryAfter)


class RelayUnavailable(RuntimeError):
    pass


class AlbumDeliveryIncomplete(RelayUnavailable):
    def __init__(self, confirmed_count: int):
        super().__init__('Telegram skipped album items; routes were not inferred')
        self.confirmed_count = confirmed_count


def topic_error(error: TelegramBadRequest) -> str | None:
    text = error.message.lower()
    if "message thread not found" in text or "topic_id_invalid" in text or "topic_deleted" in text:
        return "missing"
    if "topic_closed" in text:
        return "closed"
    return None


class TelegramRelay:
    def __init__(self, settings: Settings, *, bot: Any = None, store: ConversationStore | None = None):
        if not settings.telegram_relay or not settings.forum_topics:
            raise RelayUnavailable("Telegram relay requires forum topics")
        self.settings = settings
        self.admin_chat_id = int(settings.telegram_admin_chat_id)
        self.store = store or ConversationStore(settings.database_path)
        self.locales = Locales(settings.locales_dir, settings.languages, settings.default_language)
        # Long polling waits longer than a normal API request; keep the client
        # timeout above the Bot API `getUpdates` wait interval.
        self.bot = bot or Bot(settings.telegram_bot_token, session=AiohttpSession(timeout=max(settings.request_timeout_seconds, 30)))
        self._dialog_locks = defaultdict(asyncio.Lock)
        self._delivery_locks = defaultdict(asyncio.Lock)
        self._stopped = asyncio.Event()
        self._pending = 0
        self._ack_tasks: set[asyncio.Task] = set()
        self.diagnostics = RuntimeHealth(settings)
        self._command_times: OrderedDict[tuple[int, int], deque[float]] = OrderedDict()

    def _language(self, message: Any) -> str:
        language = getattr(getattr(message, "from_user", None), "language_code", "") or ""
        return normalize_language(language, self.settings.languages, self.settings.default_language)

    def _text(self, key: str, message: Any = None, **values) -> str:
        return self.locales.get(key, self._language(message) if message else None, bot_name=self.settings.bot_name, **values)

    def _authorized_admin(self, message: Any) -> bool:
        return bool(message.chat.id == self.admin_chat_id and message.from_user and message.from_user.id in self.settings.telegram_admin_user_ids and not getattr(message, "sender_chat", None))

    @staticmethod
    def _command(message: Any) -> str:
        text = (message.text or "").strip()
        return text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text.startswith("/") else ""

    def _supported(self, message: Any) -> bool:
        kind = getattr(message, "content_type", "text" if message.text else "unknown")
        return kind in SUPPORTED and (kind == "text" or self.settings.attachments)

    async def _call(self, method, *, track_progress=True, **kwargs):
        # Telegram 429 explicitly rejects a request. Only this definite case is
        # retried; transport errors leave delivery uncertain and are never retried.
        for attempt in range(3):
            if track_progress:
                self.diagnostics.progress('telegram')
            try:
                result = await method(**kwargs)
                if track_progress:
                    self.diagnostics.progress('telegram', success=True)
                return result
            except TelegramRetryAfter as exc:
                if track_progress:
                    self.diagnostics.progress('telegram', success=False)
                if attempt == 2 or exc.retry_after > 30:
                    raise
                await asyncio.sleep(exc.retry_after)

    def _allow_command(self, message):
        now = time.monotonic()
        for _ in range(min(128, len(self._command_times))):
            if next(iter(self._command_times.values()))[-1] > now - 60:
                break
            self._command_times.popitem(last=False)
        key = (message.chat.id, message.from_user.id)
        queue = self._command_times.get(key)
        if queue is None and len(self._command_times) >= 1024:
            return False
        if queue is None:
            queue = self._command_times[key] = deque()
        while queue and queue[0] <= now - 60:
            queue.popleft()
        if len(queue) >= 10:
            return False
        queue.append(now)
        self._command_times.move_to_end(key)
        return True

    async def _notice(self, message: Any, key: str, **values):
        if not self.settings.attachments:
            key = {'hello': 'hello_text_only', 'unsupported_type': 'unsupported_type_text_only'}.get(key, key)
        if key == "rate_limited" and "retry_after" not in values:
            values["retry_after"] = self._text('retry_moment', message)
        with suppress(TelegramAPIError, OSError, asyncio.TimeoutError):
            await message.answer(self._text(key, message, **values))

    def _retry_text(self, message: Any, seconds: int) -> str:
        if seconds < 60:
            return self._text('retry_seconds', message, seconds=seconds)
        if seconds < 3600:
            value = math.ceil(seconds / 60)
            return self._text('retry_minutes', message, minutes=value)
        value = math.ceil(seconds / 3600)
        return self._text('retry_hours', message, hours=value)

    def _ack_text(self, message: Any, seconds: int) -> str:
        text = self._text("delivered", message)
        if self.settings.delivery_ack_countdown and seconds > 0:
            text += "\n" + self._text("delivered_countdown", message, seconds=seconds)
        return text

    async def _delivery_ack(self, message: Any, *, admin: bool = False) -> None:
        enabled = self.settings.delivery_ack_admin_enabled if admin else self.settings.delivery_ack_user_enabled
        if not self.settings.delivery_ack_enabled or not enabled or self._stopped.is_set():
            return
        seconds = self.settings.delivery_ack_delete_after_seconds
        if seconds and len(self._ack_tasks) >= self.settings.queue_limit:
            logger.warning("Delivery acknowledgement capacity reached")
            return
        try:
            if admin:
                sent = await self.bot.send_message(chat_id=message.chat.id, message_thread_id=message.message_thread_id, text=self._ack_text(message, seconds))
            else:
                sent = await message.answer(self._ack_text(message, seconds))
        except (TelegramAPIError, OSError, asyncio.TimeoutError) as exc:
            logger.warning("Delivery acknowledgement send failed (%s)", type(exc).__name__)
            return
        if seconds and not self._stopped.is_set():
            task = asyncio.create_task(self._expire_ack(message, sent.message_id, time.monotonic() + seconds), name="delivery-ack")
            self._ack_tasks.add(task)
            task.add_done_callback(self._ack_tasks.discard)

    async def _expire_ack(self, message: Any, ack_id: int, deadline: float) -> None:
        try:
            if self.settings.delivery_ack_countdown:
                interval = self.settings.delivery_ack_countdown_interval_seconds
                while deadline - time.monotonic() > interval:
                    await asyncio.sleep(interval)
                    seconds = math.ceil(deadline - time.monotonic())
                    if seconds <= 0:
                        break
                    try:
                        await self.bot.edit_message_text(chat_id=message.chat.id, message_id=ack_id, text=self._ack_text(message, seconds))
                    except TelegramRetryAfter as exc:
                        # Stop countdown edits and respect the server's backoff before deletion.
                        deadline = max(deadline, time.monotonic() + exc.retry_after)
                        break
                    except (TelegramAPIError, OSError, asyncio.TimeoutError) as exc:
                        logger.warning("Delivery acknowledgement edit failed (%s)", type(exc).__name__)
                        break
            await asyncio.sleep(max(0, deadline - time.monotonic()))
            await self._call(self.bot.delete_message, track_progress=False, chat_id=message.chat.id, message_id=ack_id)
        except (TelegramAPIError, OSError, asyncio.TimeoutError) as exc:
            logger.warning("Delivery acknowledgement cleanup failed (%s)", type(exc).__name__)

    async def _allow_user(self, message: Any) -> bool:
        retry_after = self.store.reserve_user_message(
            message.from_user.id,
            ((self.settings.telegram_user_daily_limit, self.settings.telegram_user_daily_window_seconds), (self.settings.telegram_user_minute_limit, self.settings.telegram_user_minute_window_seconds)),
        )
        if retry_after is not None:
            await self._notice(message, "rate_limited", retry_after=self._retry_text(message, retry_after))
            return False
        return True

    async def _handle_message(self, message: Any, album: list[Any] | None = None):
        if not message or not message.from_user or message.from_user.is_bot:
            return
        admin = message.chat.id == self.admin_chat_id
        if admin and not self._authorized_admin(message):
            return
        if not admin and (message.chat.type != ChatType.PRIVATE or message.chat.id != message.from_user.id):
            return
        thread = getattr(message, "message_thread_id", None)
        name = self._command(message).lstrip('/')
        command = BY_NAME.get(name)
        reserved = {self.settings.telegram_website_topic_id, self.settings.telegram_system_topic_id, self.settings.telegram_email_topic_id}
        context = 'system' if admin and thread in reserved and thread is not None else 'dialog' if admin and thread else 'private' if not admin else 'system'
        if command and (command.admin or name in {'help', 'ping'} or admin):
            if command.admin and not admin:
                if self._allow_command(message):
                    await self._notice(message, 'unknown_command')
                return
            if not self._allow_command(message):
                return
            if context not in command.contexts:
                await self._notice(message, 'command_context')
                return
            if name == 'ping':
                await self._notice(message, 'ping')
                return
            if name == 'help':
                with suppress(TelegramAPIError, OSError, asyncio.TimeoutError):
                    await message.answer(help_text(self.settings, self.locales, self._language(message), admin=admin))
                return
            if name == 'health':
                self.diagnostics.database_ok = await asyncio.to_thread(self.diagnostics._database_check)
                with suppress(TelegramAPIError, OSError, asyncio.TimeoutError):
                    await message.answer(self.diagnostics.text(self.locales, self._language(message)))
                return
        if admin:
            if not thread or thread in {self.settings.telegram_website_topic_id, self.settings.telegram_system_topic_id, self.settings.telegram_email_topic_id}:
                return
            dialog = self.store.get_dialog_by_thread(thread)
            if dialog is None:
                await self._notice(message, "admin_route_missing")
                return
            user_id = dialog.user_id
        else:
            user_id = message.from_user.id
        if self._pending >= self.settings.queue_limit:
            await self._notice(message, "rate_limited")
            return
        self._pending += 1
        try:
            async with self._delivery_locks[user_id]:
                if admin:
                    await self._admin(message, self.store.get_dialog(user_id), album)
                else:
                    await self._user(message, album)
        finally:
            self._pending -= 1
            # Sequential polling normally leaves these unlocked. Retain locks
            # only while another delivery is queued for the same user.
            lock = self._delivery_locks[user_id]
            if not lock.locked() and not getattr(lock, "_waiters", None):
                self._delivery_locks.pop(user_id, None)

    async def _user(self, message: Any, album: list[Any] | None):
        user_id = message.from_user.id
        if not await self._allow_user(message):
            return
        dialog = self.store.get_dialog(user_id)
        if dialog and dialog.status == "blocked":
            await self._notice(message, "blocked")
            return
        command = self._command(message)
        if command == "/help":
            await self._notice(message, "help")
            return
        if command and command != "/start":
            await self._notice(message, "unknown_command")
            return
        if not command and not self._supported(message):
            await self._notice(message, "unsupported_type")
            return
        try:
            dialog = await self._ensure_dialog(message)
            if command == "/start":
                await self._notice(message, "hello")
                return
            if dialog is None:
                await self._notice(message, "rate_limited")
                return
            await self._deliver(message, dialog, admin=False, album=album)
        except (TelegramAPIError, OSError, asyncio.TimeoutError, RelayUnavailable, sqlite3.Error) as exc:
            await self._delivery_error(message, exc, admin=False)

    async def _delivery_error(self, message, error, *, admin):
        if isinstance(error, AlbumDeliveryIncomplete):
            key = 'delivery_partial' if error.confirmed_count else 'delivery_failed'
        else:
            key = 'delivery_failed' if isinstance(error, DEFINITE_REJECTIONS) else 'delivery_uncertain'
        logger.warning('%s delivery outcome: %s', 'Operator' if admin else 'User', key)
        await self._notice(message, ('admin_' if admin else '') + key)

    async def _ensure_dialog(self, message: Any, *, missing: bool = False) -> Dialog | None:
        user_id = message.from_user.id
        async with self._dialog_locks[user_id]:
            dialog = self.store.get_dialog(user_id)
            if dialog and not missing:
                if dialog.status != "closed":
                    return dialog
                try:
                    await self._call(self.bot.reopen_forum_topic, chat_id=self.admin_chat_id, message_thread_id=dialog.thread_id)
                    self.store.set_status(user_id, "active")
                    return self.store.get_dialog(user_id)
                except TelegramBadRequest as exc:
                    if topic_error(exc) not in {"missing", "closed"}:
                        raise
            if not self.store.allow_topic_creation(self.settings.max_topic_creations, self.settings.topic_creation_window_seconds):
                return None
            name = (message.from_user.full_name or "Contact").strip()[:64] or "Contact"
            topic = await self._call(self.bot.create_forum_topic, chat_id=self.admin_chat_id, name=self._text("topic_name", name=name)[:128])
            if dialog:
                self.store.update_thread(user_id, topic.message_thread_id)
                dialog = self.store.get_dialog(user_id)
            else:
                dialog = self.store.create_dialog(user_id, topic.message_thread_id)
            with suppress(TelegramAPIError):
                await self.bot.send_message(chat_id=self.admin_chat_id, message_thread_id=dialog.thread_id, text=self._text("topic_header", name=name, number=dialog.number))
            return dialog

    async def _admin(self, message: Any, dialog: Dialog, album: list[Any] | None):
        command = self._command(message)
        if command:
            if command == "/ban":
                self.store.set_status(dialog.user_id, "blocked")
                await self._notice(message, "admin_banned")
            elif command == "/unban":
                self.store.set_status(dialog.user_id, "active")
                await self._notice(message, "admin_unbanned")
            elif command == "/close":
                await self._call(self.bot.close_forum_topic, chat_id=self.admin_chat_id, message_thread_id=dialog.thread_id)
                self.store.set_status(dialog.user_id, "closed")
                await self._notice(message, "admin_closed")
            elif command == "/info":
                await self._notice(message, "admin_info", number=dialog.number, user_id=dialog.user_id, status=dialog.status)
            elif command == "/note":
                await self._notice(message, "admin_note_saved")
            else:
                await self._notice(message, "admin_help")
            return
        if dialog.status == "blocked":
            await self._notice(message, 'admin_dialog_blocked')
            return
        if not all(self._supported(item) for item in (album or [message])):
            await self._notice(message, 'admin_unsupported_type')
            return
        try:
            await self._deliver(message, dialog, admin=True, album=album)
        except (TelegramAPIError, OSError, asyncio.TimeoutError, RelayUnavailable, sqlite3.Error) as exc:
            await self._delivery_error(message, exc, admin=True)

    async def _deliver(self, message: Any, dialog: Dialog, *, admin: bool, album: list[Any] | None = None):
        target = dialog.user_id if admin else self.admin_chat_id
        source_reply = getattr(message, "reply_to_message", None)
        route = None
        if source_reply:
            route = self.store.route_for_admin_message(source_reply.message_id) if admin else self.store.route_for_user_message(dialog.user_id, source_reply.message_id)
            if route and (route[0] != dialog.user_id or route[2] != dialog.thread_id):
                route = None
            # The topic itself is an unambiguous route. If an operator replies
            # to the topic header or another bot/service message, preserve the
            # delivery target but omit a quoted reply rather than guessing a
            # message pair that does not exist.
        messages = sorted(album or [message], key=lambda item: item.message_id)
        # Reserve a whole album atomically.  Claiming items one by one leaves
        # a partial `sending` set when a duplicate update or crash interrupts
        # the loop, permanently suppressing the rest of the album.
        if not self.store.claim_deliveries(message.chat.id, [item.message_id for item in messages], target):
            # A replay of a partial album cannot be mapped safely.
            return
        kwargs = dict(chat_id=target, from_chat_id=message.chat.id)
        if not admin:
            kwargs["message_thread_id"] = dialog.thread_id
        try:
            if len(messages) > 1:
                # copyMessages preserves the original album. It has no Reply
                # option; do not invent ID pairs if Telegram skips an item.
                copies = await self._call(self.bot.copy_messages, **kwargs, message_ids=[item.message_id for item in messages], remove_caption=False)
                if len(copies) != len(messages):
                    raise AlbumDeliveryIncomplete(len(copies))
            else:
                if route and route[1] is not None:
                    kwargs["reply_parameters"] = ReplyParameters(message_id=route[1], allow_sending_without_reply=True)
                try:
                    copied = await self._call(self.bot.copy_message, **kwargs, message_id=message.message_id)
                except TelegramBadRequest as exc:
                    if admin or not topic_error(exc):
                        raise
                    if topic_error(exc) == "missing":
                        dialog = await self._ensure_dialog(message, missing=True)
                    else:
                        self.store.set_status(dialog.user_id, "closed")
                        dialog = await self._ensure_dialog(message)
                    if dialog is None:
                        raise RelayUnavailable("Topic creation limit")
                    kwargs["message_thread_id"] = dialog.thread_id
                    kwargs.pop("reply_parameters", None)
                    copied = await self._call(self.bot.copy_message, **kwargs, message_id=message.message_id)
                copies = [copied]
            for item, copied in zip(messages, copies, strict=True):
                self.store.add_route(
                    admin_message_id=item.message_id if admin else copied.message_id,
                    user_message_id=copied.message_id if admin else item.message_id,
                    user_id=dialog.user_id,
                    thread_id=dialog.thread_id,
                    source_message_id=item.message_id,
                    source_chat_id=message.chat.id,
                    target_chat_id=target,
                )
                self.store.delivery_state(message.chat.id, item.message_id, target, "delivered")
        except (TelegramAPIError, OSError, asyncio.TimeoutError, RelayUnavailable, sqlite3.Error):
            for item in messages:
                # A later SQLite failure can occur after an earlier item has
                # already been recorded as delivered. Preserve that definite
                # outcome and only downgrade still-sending claims.
                with suppress(ValueError, sqlite3.Error):
                    self.store.delivery_state(message.chat.id, item.message_id, target, "uncertain")
            raise
        # Notification failures must never change a confirmed delivery claim.
        await self._delivery_ack(message, admin=admin)

    async def validate_telegram(self):
        chat = await self.bot.get_chat(self.admin_chat_id)
        me = await self.bot.get_me()
        self.store.bind_identity(str(me.id), self.admin_chat_id, legacy_token=self.settings.telegram_bot_token)
        member = await self.bot.get_chat_member(self.admin_chat_id, me.id)
        webhook = await self.bot.get_webhook_info()
        if chat.type != ChatType.SUPERGROUP or not chat.is_forum or not getattr(member, "can_manage_topics", False):
            raise RelayUnavailable("Admin chat must be a forum supergroup and bot must manage topics")
        if webhook.url:
            raise RelayUnavailable("Remove the existing webhook before enabling polling")

    async def run(self, *, validated: bool = False, locked: bool = False):
        if not self.settings.telegram_polling_enabled:
            return
        with nullcontext() if locked else ProcessLock(self.settings.database_path):
            if not validated:
                while not self._stopped.is_set():
                    self.diagnostics.progress('telegram')
                    try:
                        await self.validate_telegram()
                        self.diagnostics.progress('telegram', success=True)
                        break
                    except (TelegramNetworkError, TelegramServerError, OSError, asyncio.TimeoutError, TelegramRetryAfter) as exc:
                        self.diagnostics.progress('telegram', success=False)
                        await self.diagnostics.pause('telegram', exc.retry_after if isinstance(exc, TelegramRetryAfter) else 5)
            offset = 0
            while not self._stopped.is_set():
                try:
                    self.diagnostics.progress('telegram')
                    updates = await self.bot.get_updates(offset=offset, timeout=20, limit=min(100, self.settings.queue_limit), allowed_updates=["message"])
                    self.diagnostics.progress('telegram', success=True, poll=True)
                    if updates and getattr(updates[-1].message, "media_group_id", None):
                        await asyncio.sleep(.4)
                        # Read from the same offset: the album is not acknowledged
                        # until the next iteration, after delivery has completed.
                        updates = await self.bot.get_updates(offset=offset, timeout=0, limit=min(100, self.settings.queue_limit), allowed_updates=["message"])
                        self.diagnostics.progress('telegram', success=True, poll=True)
                    index = 0
                    while index < len(updates):
                        update = updates[index]
                        group = [update]
                        album_id = getattr(update.message, "media_group_id", None)
                        index += 1
                        while album_id and index < len(updates) and len(group) < 10 and getattr(updates[index].message, "media_group_id", None) == album_id and updates[index].message.chat.id == update.message.chat.id:
                            group.append(updates[index])
                            index += 1
                        if not all(self.store.has_update(item.update_id) for item in group):
                            try:
                                await self._handle_message(update.message, [item.message for item in group] if len(group) > 1 else None)
                            except (TelegramAPIError, OSError, asyncio.TimeoutError, RelayUnavailable):
                                logger.warning("Update delivery failed; not automatically retried")
                            for item in group:
                                self.store.remember_update(item.update_id)
                        offset = group[-1].update_id + 1
                except TelegramConflictError:
                    raise RelayUnavailable("Another polling consumer or webhook owns this bot") from None
                except TelegramRetryAfter as exc:
                    self.diagnostics.progress('telegram', success=False)
                    await self.diagnostics.pause('telegram', exc.retry_after)
                except TelegramAPIError as exc:
                    self.diagnostics.progress('telegram', success=False)
                    logger.warning("Polling temporarily unavailable: %s", type(exc).__name__)
                    await asyncio.sleep(2)

    async def stop(self):
        self._stopped.set()
        tasks = list(self._ack_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._ack_tasks.clear()
        await self.bot.session.close()

    async def send_system_notice(self, text: str):
        if self.settings.telegram_system_topic_id:
            with suppress(TelegramAPIError):
                await self.bot.send_message(chat_id=self.admin_chat_id, message_thread_id=self.settings.telegram_system_topic_id, text=text)
