"""SQLite persistence for Telegram conversation routes.

Only routing metadata is stored. Message text and media never enter this
database; Telegram remains the source of conversation history.
"""
from __future__ import annotations

import sqlite3
import threading
import time
import hashlib
import math
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Dialog:
    user_id: int
    thread_id: int
    number: int
    status: str


class ConversationStore:
    def __init__(self, database_path: str | Path) -> None:
        self.path = Path(database_path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS relay_dialogs (
                    user_id INTEGER PRIMARY KEY,
                    thread_id INTEGER NOT NULL UNIQUE,
                    number INTEGER NOT NULL UNIQUE,
                    status TEXT NOT NULL CHECK(status IN ('active', 'closed', 'blocked')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS relay_message_routes (
                    admin_message_id INTEGER PRIMARY KEY,
                    user_message_id INTEGER,
                    user_id INTEGER NOT NULL,
                    thread_id INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_relay_routes_user_message
                    ON relay_message_routes(user_message_id);
                CREATE INDEX IF NOT EXISTS idx_relay_routes_thread
                    ON relay_message_routes(thread_id);
                CREATE TABLE IF NOT EXISTS relay_updates (
                    update_id INTEGER PRIMARY KEY,
                    processed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS relay_user_events (
                    user_id INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_relay_user_events_time
                    ON relay_user_events(user_id, created_at);
                CREATE TABLE IF NOT EXISTS relay_identity (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), fingerprint TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS relay_topic_events (created_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS relay_deliveries (
                    source_chat_id INTEGER NOT NULL,
                    source_message_id INTEGER NOT NULL,
                    target_chat_id INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    PRIMARY KEY(source_chat_id, source_message_id, target_chat_id)
                );
                """
            )

    def get_dialog(self, user_id: int) -> Dialog | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT user_id, thread_id, number, status FROM relay_dialogs WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
        return Dialog(**dict(row)) if row else None

    def get_dialog_by_thread(self, thread_id: int) -> Dialog | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT user_id, thread_id, number, status FROM relay_dialogs WHERE thread_id = ?",
                (int(thread_id),),
            ).fetchone()
        return Dialog(**dict(row)) if row else None

    def create_dialog(self, user_id: int, thread_id: int) -> Dialog:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT user_id, thread_id, number, status FROM relay_dialogs WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            if existing:
                conn.rollback()
                return Dialog(**dict(existing))
            number = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM relay_dialogs").fetchone()[0]
            conn.execute(
                "INSERT INTO relay_dialogs(user_id, thread_id, number, status, created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?)",
                (int(user_id), int(thread_id), int(number), now, now),
            )
            conn.commit()
        return Dialog(int(user_id), int(thread_id), int(number), "active")

    def set_status(self, user_id: int, status: str) -> None:
        if status not in {"active", "closed", "blocked"}:
            raise ValueError("invalid dialog status")
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE relay_dialogs SET status = ?, updated_at = ? WHERE user_id = ?",
                (status, time.time(), int(user_id)),
            )

    def update_thread(self, user_id: int, thread_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE relay_dialogs SET thread_id = ?, status = 'active', updated_at = ? WHERE user_id = ?",
                (int(thread_id), time.time(), int(user_id)),
            )

    def add_route(self, *, admin_message_id: int, user_message_id: int | None, user_id: int, thread_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO relay_message_routes(admin_message_id, user_message_id, user_id, thread_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (int(admin_message_id), int(user_message_id) if user_message_id is not None else None, int(user_id), int(thread_id), time.time()),
            )

    def route_for_admin_message(self, message_id: int) -> tuple[int, int | None, int] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT user_id, user_message_id, thread_id FROM relay_message_routes WHERE admin_message_id = ?",
                (int(message_id),),
            ).fetchone()
        return (int(row[0]), int(row[1]) if row[1] is not None else None, int(row[2])) if row else None

    def route_for_user_message(self, user_id: int, message_id: int) -> tuple[int, int | None, int] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT user_id, admin_message_id, thread_id FROM relay_message_routes WHERE user_id = ? AND user_message_id = ? ORDER BY created_at DESC LIMIT 1",
                (int(user_id), int(message_id)),
            ).fetchone()
        return (int(row[0]), int(row[1]) if row[1] is not None else None, int(row[2])) if row else None

    def remember_update(self, update_id: int) -> bool:
        """Return false when an update was already processed."""
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM relay_updates WHERE processed_at <= ?", (time.time() - 7 * 86400,))
            try:
                conn.execute("INSERT INTO relay_updates(update_id, processed_at) VALUES (?, ?)", (int(update_id), time.time()))
                return True
            except sqlite3.IntegrityError:
                return False

    def has_update(self, update_id: int) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute("SELECT 1 FROM relay_updates WHERE update_id = ?", (int(update_id),)).fetchone() is not None

    def allow_user_message(self, user_id: int, *, limit: int, window_seconds: int) -> bool:
        return self.reserve_user_message(user_id, ((limit, window_seconds),)) is None

    def reserve_user_message(self, user_id: int, limits: tuple[tuple[int, int], ...]) -> int | None:
        """Atomically consume one message slot; return retry seconds when blocked."""
        limits = tuple((int(limit), int(window)) for limit, window in limits if limit > 0 and window > 0)
        if not limits:
            return None
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM relay_user_events WHERE created_at <= ?", (now - max(window for _, window in limits),))
            retry_after = 0
            for limit, window in limits:
                count = conn.execute("SELECT COUNT(*) FROM relay_user_events WHERE user_id = ? AND created_at > ?", (int(user_id), now - window)).fetchone()[0]
                if count >= limit:
                    oldest = conn.execute("SELECT MIN(created_at) FROM relay_user_events WHERE user_id = ? AND created_at > ?", (int(user_id), now - window)).fetchone()[0]
                    retry_after = max(retry_after, math.ceil(oldest + window - now))
            if retry_after:
                conn.rollback()
                return max(1, retry_after)
            conn.execute("INSERT INTO relay_user_events(user_id, created_at) VALUES (?, ?)", (int(user_id), now))
            conn.commit()
            return None

    def close(self) -> None:
        return None

    def bind_identity(self, bot_identity: str, admin_chat_id: int, *, legacy_token: str | None = None) -> None:
        fingerprint = hashlib.sha256(f"bot:{bot_identity}:{admin_chat_id}".encode()).hexdigest()
        legacy_fingerprint = hashlib.sha256(f"{legacy_token}:{admin_chat_id}".encode()).hexdigest() if legacy_token else None
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT OR IGNORE INTO relay_identity VALUES (1, ?)", (fingerprint,))
            row = conn.execute("SELECT fingerprint FROM relay_identity WHERE singleton = 1").fetchone()
            if row[0] == legacy_fingerprint:
                conn.execute("UPDATE relay_identity SET fingerprint = ? WHERE singleton = 1", (fingerprint,))
            elif row[0] != fingerprint:
                conn.rollback()
                raise ValueError("Database is already bound to another bot or administrative group")
            conn.commit()

    def allow_topic_creation(self, limit: int, window_seconds: int) -> bool:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM relay_topic_events WHERE created_at <= ?", (now - window_seconds,))
            if conn.execute("SELECT COUNT(*) FROM relay_topic_events").fetchone()[0] >= limit:
                conn.rollback()
                return False
            conn.execute("INSERT INTO relay_topic_events VALUES (?)", (now,))
            conn.commit()
            return True

    def claim_delivery(self, source_chat: int, source_message: int, target_chat: int) -> bool:
        # Retain a pre-send claim after an ambiguous error or crash. It must be
        # reconciled manually rather than risk sending the same message twice.
        with self._lock, self._connect() as conn:
            result = conn.execute("INSERT OR IGNORE INTO relay_deliveries VALUES (?, ?, ?, 'sending')", (source_chat, source_message, target_chat))
            return result.rowcount == 1

    def delivery_state(self, source_chat: int, source_message: int, target_chat: int, state: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE relay_deliveries SET state = ? WHERE source_chat_id = ? AND source_message_id = ? AND target_chat_id = ?", (state, source_chat, source_message, target_chat))
