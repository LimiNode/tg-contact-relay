"""Poll a mailbox and forward new messages to a Telegram topic."""
from __future__ import annotations

import asyncio
import hashlib
import imaplib
import logging
import re
import socket
import sqlite3
import ssl
import time
import unicodedata
from contextlib import closing, contextmanager, nullcontext
from email import errors, policy
from email.message import EmailMessage
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path

from .config import Settings
from .telegram import TelegramClient, TelegramError, TelegramTransportError
from .email_files import collect_attachments, SKIP_REASONS
from .health import RuntimeHealth
from .locales import Locales


log = logging.getLogger(__name__)
_BATCH_SIZE = 20
_UID_WINDOW_SIZE = 10000
_RETRY_BATCH_SIZE = 5
_TEXT_LIMIT = 4000


class MimeLimitError(ValueError):
    pass


def _failure_category(exc: Exception) -> str:
    # Never inspect exception text: it can contain credentials or mail content.
    if isinstance(exc, sqlite3.Error):
        return "sqlite"
    if isinstance(exc, ssl.SSLError):
        return "tls"
    if isinstance(exc, socket.gaierror):
        return "dns"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ConnectionError):
        return "tcp"
    if isinstance(exc, imaplib.IMAP4.error):
        return "imap"
    if isinstance(exc, TelegramTransportError):
        return "telegram_transport"
    if isinstance(exc, TelegramError):
        return "telegram_rejected" if exc.definite else "telegram_delivery"
    if isinstance(exc, OSError):
        return "io"
    if isinstance(exc, MimeLimitError):
        return "mime_limit"
    if isinstance(exc, errors.MessageError):
        return "mime"
    return "processing"


class _BoundedIMAP(imaplib.IMAP4_SSL):
    def __init__(self, host: str, port: int, *, timeout: float, max_literal: int, operation=None):
        self._operation = operation or (lambda stage: nullcontext())
        self.max_literal = max_literal
        self._remaining_literal = max_literal
        super().__init__(host, port, ssl_context=ssl.create_default_context(), timeout=timeout)
        self.debug = 0

    def _create_socket(self, timeout):
        # Same verified-TLS connection as IMAP4_SSL, with separate TCP/TLS scopes.
        with self._operation("connect"):
            sock = imaplib.IMAP4._create_socket(self, timeout)
        try:
            with self._operation("tls"):
                return self.ssl_context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise

    def uid(self, command, *args):
        self._remaining_literal = self.max_literal
        return super().uid(command, *args)

    def read(self, size: int) -> bytes:
        if size > self._remaining_literal:
            raise self.abort("IMAP literal exceeds the fetch limit")
        self._remaining_literal -= size
        data = super().read(size)
        if len(data) != size:
            raise self.abort("Incomplete IMAP literal")
        return data


def _quote_imap(value: str) -> str:
    if not value.isascii() or not value.isprintable():
        raise imaplib.IMAP4.error("Invalid IMAP argument")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ok(reply):
    status, data = reply
    if status != "OK":
        raise imaplib.IMAP4.error("IMAP command failed")
    return data


def _uid_number(data) -> int:
    if not data or not isinstance(data[0], bytes) or not re.fullmatch(rb"[0-9]{1,10}", data[0]):
        raise imaplib.IMAP4.error("Missing or invalid mailbox UID metadata")
    number = int(data[0])
    if not 0 < number <= 2**32 - 1:
        raise imaplib.IMAP4.error("Invalid mailbox UID")
    return number


def _search(mail, first: int, last: int) -> list[int]:
    if first > last:
        return []
    data = _ok(mail.uid("SEARCH", None, "UID", f"{first}:{last}"))
    if not data or data[0] in (None, b""):
        return []
    return sorted({uid for token in data[0].split() if first <= (uid := _uid_number([token])) <= last})


def _fetch(mail, uid: int, limit: int) -> bytes | None:
    data = _ok(mail.uid("FETCH", str(uid), f"(UID BODY.PEEK[]<0.{limit + 1}>)"))
    matched = None
    for index, item in enumerate(data):
        if not isinstance(item, tuple):
            continue
        header, raw = item
        trailer = data[index + 1] if index + 1 < len(data) else None
        match = re.fullmatch(rb"[1-9][0-9]* \((?:UID ([1-9][0-9]{0,9}) )?BODY\[\]<0> \{([0-9]{1,10})\}",
                             header, re.IGNORECASE)
        if not match or not isinstance(trailer, bytes):
            continue
        response_uid, length = match.groups()
        if response_uid is None:
            tail = re.fullmatch(rb" UID ([1-9][0-9]{0,9})\)", trailer, re.IGNORECASE)
            response_uid = tail[1] if tail else None
        elif trailer != b")":
            continue
        if response_uid != str(uid).encode():
            continue
        if matched is not None or len(raw) != int(length) or len(raw) > limit + 1:
            raise imaplib.IMAP4.error("Invalid IMAP fetch literal")
        matched = raw
    if matched is not None:
        return matched
    if data not in ([], [None]):
        raise imaplib.IMAP4.error("IMAP fetch did not match the requested UID")
    return None  # The message was expunged after SEARCH.


class _HTMLText(HTMLParser):
    _hidden_tags = {"head", "script", "style", "template", "svg", "iframe", "object"}
    _line_tags = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre"}

    def __init__(self):
        super().__init__()
        self.hidden: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self._hidden_tags:
            self.hidden.append(tag)
        elif not self.hidden and tag in self._line_tags:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        elif not self.hidden and tag in self._line_tags:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _plain(value: str) -> str:
    return "".join(char for char in value.replace("\r\n", "\n").replace("\r", "\n")
                   if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cs"}).strip()


def _text_content(part: EmailMessage) -> str:
    try:
        return _plain(part.get_content())
    except LookupError:
        return _plain((part.get_payload(decode=True) or b"").decode("utf-8", errors="replace"))


def _limit(value: str, size: int, suffix: str) -> str:
    # Bound UTF-16 units conservatively for Telegram's text limits.
    encoded = value.encode("utf-16-le")
    if len(encoded) <= size * 2:
        return value
    return encoded[: (size - len(suffix)) * 2].decode("utf-16-le", errors="ignore") + suffix


def _email_message(raw: bytes, *, attachment_limit: int, config: Settings | None = None, locales: Locales | None = None) -> tuple[str, list[tuple[str, bytes]]]:
    config = config or Settings()
    locales = locales or Locales(config.locales_dir, config.languages, config.default_language)
    text_for = locales.get
    count = 0
    def factory(**kwargs):
        nonlocal count
        count += 1
        if count > config.email_max_mime_parts:
            raise MimeLimitError('MIME part limit')
        return EmailMessage(**kwargs)
    message = BytesParser(_class=factory, policy=policy.default).parsebytes(raw)
    sender = _limit(" ".join(_plain(str(message.get("From", ""))).split()), 400, "…") or text_for('email_unknown')
    subject = _limit(" ".join(_plain(str(message.get("Subject", ""))).split()), 400, "…") or text_for('email_no_subject')
    part = message.get_body(preferencelist=("plain", "html"))
    body = _text_content(part) if part is not None else ""
    if part is not None and part.get_content_type() == "text/html":
        parser = _HTMLText()
        parser.feed(body)
        parser.close()
        body = _plain("".join(parser.parts))
    attachments = []
    skipped = []
    if attachment_limit:
        attachments, skipped = collect_attachments(message, limit=attachment_limit,
            total_limit=config.email_max_total_attachment_bytes, count_limit=config.email_max_attachment_count,
            inline=config.email_forward_inline_images, allowed=config.email_allowed_extensions,
            labels={reason: text_for(key) for reason, key in SKIP_REASONS.items()})
    text = f"{text_for('email_title')}\n{text_for('email_from')}: {sender}\n{text_for('contact_subject')}: {subject}\n\n{body or text_for('email_no_body')}"
    if skipped:
        notice = '\n\n' + text_for('email_skipped') + '\n' + '\n'.join(skipped)
        notice = _limit(notice, 1500, '…')
        text = _limit(text, _TEXT_LIMIT - len(notice.encode('utf-16-le')) // 2, '\n' + text_for('email_truncated')) + notice
    return _limit(text, _TEXT_LIMIT, '\n\n' + text_for('email_truncated')), attachments


class _EmailState:
    def __init__(self, path: Path, mailbox: str, folder: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.key = mailbox, folder
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS email_mailboxes (
                    mailbox TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    uidvalidity INTEGER NOT NULL,
                    scanned_uid INTEGER NOT NULL,
                    PRIMARY KEY (mailbox, folder)
                );
                CREATE TABLE IF NOT EXISTS email_deliveries (
                    mailbox TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    uidvalidity INTEGER NOT NULL,
                    uid INTEGER NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending', 'delivered', 'retry', 'uncertain', 'skipped')),
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (mailbox, folder, uidvalidity, uid)
                );
                CREATE INDEX IF NOT EXISTS idx_email_retries
                    ON email_deliveries(mailbox, folder, uidvalidity, state, updated_at);
            """)

    def _connect(self):
        return closing(sqlite3.connect(self.path, timeout=5, isolation_level=None))

    def prepare(self, validity: int, uidnext: int, import_existing: bool) -> tuple[int, int]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            quarantined = conn.execute(
                """UPDATE email_deliveries SET state = 'uncertain', updated_at = ?
                   WHERE mailbox = ? AND folder = ? AND state = 'pending'""",
                (time.time(), *self.key),
            ).rowcount
            previous = conn.execute(
                "SELECT uidvalidity, scanned_uid FROM email_mailboxes WHERE mailbox = ? AND folder = ?", self.key,
            ).fetchone()
            if previous is not None and previous[0] == validity:
                conn.commit()
                return previous[1], quarantined
            cursor = 0 if previous is None and import_existing else uidnext - 1
            conn.execute(
                """INSERT INTO email_mailboxes VALUES (?, ?, ?, ?)
                   ON CONFLICT(mailbox, folder) DO UPDATE SET
                   uidvalidity = excluded.uidvalidity, scanned_uid = excluded.scanned_uid""",
                (*self.key, validity, cursor),
            )
            conn.execute(
                """UPDATE email_deliveries SET state = 'skipped', updated_at = ?
                   WHERE mailbox = ? AND folder = ? AND uidvalidity != ? AND state = 'retry'""",
                (time.time(), *self.key, validity),
            )
            conn.commit()
            if previous is not None:
                log.warning("Mailbox UIDVALIDITY changed. Existing mail may have been skipped. Compare the mailbox with the Email topic before forwarding manually.")
            return cursor, quarantined

    def retries(self, validity: int) -> list[int]:
        with self._connect() as conn:
            return [row[0] for row in conn.execute(
                """SELECT uid FROM email_deliveries
                   WHERE mailbox = ? AND folder = ? AND uidvalidity = ? AND state = 'retry'
                   ORDER BY updated_at, uid LIMIT ?""",
                (*self.key, validity, _RETRY_BATCH_SIZE),
            )]

    def claim(self, validity: int, uid: int) -> bool:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            claimed = conn.execute(
                """INSERT INTO email_deliveries VALUES (?, ?, ?, ?, 'pending', ?)
                   ON CONFLICT(mailbox, folder, uidvalidity, uid) DO UPDATE SET
                   state = 'pending', updated_at = excluded.updated_at WHERE state = 'retry'""",
                (*self.key, validity, uid, time.time()),
            ).rowcount
            conn.execute(
                """UPDATE email_mailboxes SET scanned_uid = MAX(scanned_uid, ?)
                   WHERE mailbox = ? AND folder = ? AND uidvalidity = ?""",
                (uid, *self.key, validity),
            )
            conn.commit()
            return claimed == 1

    def finish(self, validity: int, uid: int, state: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE email_deliveries SET state = ?, updated_at = ?
                   WHERE mailbox = ? AND folder = ? AND uidvalidity = ? AND uid = ? AND state = 'pending'""",
                (state, time.time(), *self.key, validity, uid),
            )

    def skip_missing(self, validity: int, last: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE email_mailboxes SET scanned_uid = MAX(scanned_uid, ?)
                   WHERE mailbox = ? AND folder = ? AND uidvalidity = ?""",
                (last, *self.key, validity),
            )


class EmailRelay:
    def __init__(self, settings: Settings, telegram: TelegramClient):
        self.settings = settings
        self.locales = Locales(settings.locales_dir, settings.languages, settings.default_language)
        self.telegram = telegram
        self.health = "starting"
        self._stop = asyncio.Event()
        self._state: _EmailState | None = None
        self.diagnostics = RuntimeHealth(settings)
        self._poll_fault: tuple[str, str] | None = None
        self._fault_serial = 0
        self._failed_polls = 0
        self._degraded_since: float | None = None

    @contextmanager
    def _operation(self, stage: str):
        serial = self._fault_serial
        try:
            yield
        except Exception as exc:
            # Nested connect/TLS scopes report the innermost failure only once.
            if self._fault_serial == serial:
                category = _failure_category(exc)
                self._fault_serial += 1
                if self._poll_fault is None:
                    self._poll_fault = stage, category
                log.warning("Email operation failed stage=%s category=%s", stage, category)
            raise

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        try:
            while not self._stop.is_set():
                poll = asyncio.create_task(self.poll_once())
                try:
                    await asyncio.shield(poll)
                except asyncio.CancelledError:
                    self.stop()
                    # The instance lock must outlive the IMAP thread and its socket.
                    while not poll.done():
                        try:
                            await asyncio.shield(poll)
                        except asyncio.CancelledError:
                            continue
                    poll.result()
                    raise
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.settings.email_poll_interval_seconds)
                except TimeoutError:
                    pass
        finally:
            self.health = "stopped"

    async def poll_once(self) -> None:
        self._poll_fault = None
        self.diagnostics.progress('email')
        try:
            healthy = await self._poll()
        except (imaplib.IMAP4.error, OSError, sqlite3.Error):
            if self.health != "degraded":
                log.warning("Email polling failed. The relay will reconnect.")
            self.health = "degraded"
            self.diagnostics.progress('email', success=False)
        else:
            self.health = "ok" if healthy else "degraded"
            self.diagnostics.progress('email', success=healthy)
        if self.health == "degraded":
            now = time.monotonic()
            if self._degraded_since is None:
                self._degraded_since = now
            self._failed_polls += 1
            stage, category = self._poll_fault or ("poll", "unavailable")
            log.warning("Email poll degraded stage=%s category=%s consecutive_failures=%d degraded_seconds=%d",
                        stage, category, self._failed_polls, max(0, int(now - self._degraded_since)))
        elif self._failed_polls:
            log.info("Email polling recovered consecutive_failures=%d degraded_seconds=%d",
                     self._failed_polls, max(0, int(time.monotonic() - self._degraded_since)))
            self._failed_polls = 0
            self._degraded_since = None

    def _connect(self):
        config = self.settings
        with self._operation("login"):
            username = _quote_imap(config.email_username)
            _quote_imap(config.email_app_password)
        with self._operation("select"):
            folder = _quote_imap(config.email_folder)
        with self._operation("connect"):
            mail = _BoundedIMAP(
                config.email_imap_host, config.email_imap_port, timeout=config.request_timeout_seconds,
                max_literal=config.email_max_message_bytes + 1, operation=self._operation,
            )
        try:
            with self._operation("login"):
                _ok(mail.login(username, config.email_app_password))
            with self._operation("select"):
                _ok(mail.select(folder, readonly=not config.email_mark_as_read))
                validity = _uid_number(mail.response("UIDVALIDITY")[1])
                uidnext = _uid_number(mail.response("UIDNEXT")[1])
        except BaseException:
            with self._operation("close"):
                mail.shutdown()
            raise
        return mail, validity, uidnext

    def _make_state(self) -> _EmailState:
        config = self.settings
        identity = f"{config.email_imap_host.lower()}\0{config.email_imap_port}\0{config.email_username}"
        mailbox = hashlib.sha256(identity.encode()).hexdigest()
        return _EmailState(config.database_file, mailbox, config.email_folder)

    async def _poll(self) -> bool:
        config = self.settings
        if self._state is None:
            with self._operation("state"):
                self._state = await asyncio.to_thread(self._make_state)
        state = self._state
        mail, validity, uidnext = await asyncio.to_thread(self._connect)
        self.diagnostics.progress('email')
        try:
            with self._operation("state"):
                cursor, quarantined = await asyncio.to_thread(
                    state.prepare, validity, uidnext, config.email_import_existing_messages,
                )
            if quarantined:
                log.warning("Found %d interrupted email deliveries. Check the original mailbox and Telegram topic.",
                            quarantined)
            with self._operation("state"):
                retries = await asyncio.to_thread(state.retries, validity)
            last = min(uidnext - 1, cursor + _UID_WINDOW_SIZE)
            with self._operation("search"):
                fresh = await asyncio.to_thread(_search, mail, cursor + 1, last)
            self.diagnostics.progress('email', success=True, poll=True)
            healthy = True
            for uid in fresh[:_BATCH_SIZE] + retries:
                if self._stop.is_set():
                    return healthy
                delivered = await self._process(mail, state, validity, uid)
                healthy = healthy and delivered
            if len(fresh) <= _BATCH_SIZE:
                with self._operation("state"):
                    await asyncio.to_thread(state.skip_missing, validity, last)
            return healthy
        finally:
            with self._operation("close"):
                await asyncio.to_thread(mail.shutdown)

    async def _process(self, mail, state: _EmailState, validity: int, uid: int) -> bool:
        config = self.settings
        self.diagnostics.progress('email')
        with self._operation("fetch"):
            raw = await asyncio.to_thread(_fetch, mail, uid, config.email_max_message_bytes)
        self.diagnostics.progress('email')
        if raw is None:
            with self._operation("state"):
                if await asyncio.to_thread(state.claim, validity, uid):
                    await asyncio.to_thread(state.finish, validity, uid, "skipped")
            return True
        if len(raw) > config.email_max_message_bytes:
            text = self.locales.get('email_size_limit')
            attachments = []
        else:
            try:
                text, attachments = await asyncio.to_thread(
                    _email_message, raw,
                    attachment_limit=config.email_max_attachment_bytes if config.email_forward_attachments else 0,
                    config=config,
                    locales=self.locales,
                )
            except MimeLimitError as exc:
                log.warning("Email processing fallback stage=decode category=%s", _failure_category(exc))
                text = self.locales.get('email_mime_limit')
                attachments = []
            except (errors.MessageError, ValueError, TypeError, LookupError, AssertionError, RecursionError) as exc:
                log.warning("Email processing fallback stage=decode category=%s", _failure_category(exc))
                text = self.locales.get('email_decode_error')
                attachments = []
        if self._stop.is_set():
            return True
        with self._operation("state"):
            if not await asyncio.to_thread(state.claim, validity, uid):
                return True
        confirmed = False
        topic_id = config.telegram_email_topic_id
        try:
            with self._operation("delivery"):
                parent_id = await self.telegram.send_text(text, topic_id=topic_id)
            self.diagnostics.progress('email')
            confirmed = True
            if attachments and (type(parent_id) is not int or parent_id <= 0):
                with self._operation("delivery"):
                    raise TelegramTransportError('Email notification has no confirmed reply target')
            for filename, content in attachments:
                method = self.telegram.send_photo if not config.email_images_as_documents and filename.rsplit('.', 1)[-1].lower() in {'jpg', 'jpeg', 'png'} else self.telegram.send_document
                with self._operation("delivery"):
                    await method(filename, content, topic_id=topic_id, reply_to_message_id=parent_id)
                self.diagnostics.progress('email')
        except TelegramError as exc:
            result = "retry" if exc.definite and not confirmed else "uncertain"
            with self._operation("state"):
                await asyncio.to_thread(state.finish, validity, uid, result)
            if result == "uncertain":
                log.warning("Email delivery is uncertain. Check the original mailbox and Telegram topic.")
            elif self.health != "degraded":
                log.warning("Telegram rejected an email notification. The relay will retry.")
            return False
        with self._operation("state"):
            await asyncio.to_thread(state.finish, validity, uid, "delivered")
        if config.email_mark_as_read:
            with self._operation("mark_read"):
                await asyncio.to_thread(lambda: _ok(mail.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Seen)")))
        return True
