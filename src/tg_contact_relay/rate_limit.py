"""Persistent, atomic rate limiting backed by SQLite."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import sqlite3
import threading
import time
import math
from collections import OrderedDict, deque
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path


class RateLimitExceeded(RuntimeError):
    def __init__(self, retry_after: int, scope: str) -> None:
        super().__init__(scope)
        self.retry_after = max(1, int(retry_after))
        self.scope = scope


@dataclass(frozen=True, slots=True)
class Reservation:
    row_id: int
    ip_hash: str
    created_at: float


class RateLimiter:
    """Reserve accepted-message capacity before sending, then commit or release.

    SQLite's ``BEGIN IMMEDIATE`` serializes reservations across Uvicorn workers,
    preventing two concurrent requests from both observing the same free slot.
    Only a keyed digest of the client address is persisted.
    """

    def __init__(
        self,
        database_path: str | Path,
        secret: str,
        *,
        max_requests: int = 3,
        window_seconds: int = 86400,
        global_per_day: int = 100,
        incoming_limit: int = 30,
        incoming_window_seconds: int = 60,
        incoming_max_keys: int = 10000,
    ) -> None:
        if not secret:
            raise ValueError("RATE_LIMIT_SECRET is required")
        self.path = Path(database_path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.secret = secret.encode("utf-8")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.global_per_day = global_per_day
        self.incoming_limit = incoming_limit
        self.incoming_window_seconds = incoming_window_seconds
        if incoming_max_keys < 1:
            raise ValueError("incoming_max_keys must be positive")
        self.incoming_max_keys = incoming_max_keys
        self._db_lock = threading.Lock()
        self._incoming_lock = threading.Lock()
        self._incoming: OrderedDict[str, deque[float]] = OrderedDict()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS rate_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ip_hash TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'accepted'))
                );
                CREATE INDEX IF NOT EXISTS idx_rate_events_ip_time
                    ON rate_events(ip_hash, created_at);
                CREATE INDEX IF NOT EXISTS idx_rate_events_status_time
                    ON rate_events(status, created_at);
                """
            )

    def hash_ip(self, ip: str) -> str:
        try:
            normalized = str(ipaddress.ip_address(ip))
        except ValueError:
            normalized = ip.strip() or "unknown"
        return hmac.new(self.secret, normalized.encode("utf-8"), hashlib.sha256).hexdigest()

    def check_incoming(self, ip_hash: str, now: float | None = None) -> None:
        """Cheap temporary limiter used before CAPTCHA and Telegram calls."""
        if self.incoming_limit <= 0:
            return
        now = time.time() if now is None else now
        cutoff = now - self.incoming_window_seconds
        with self._incoming_lock:
            self._prune_incoming(cutoff, 128)
            queue = self._incoming.get(ip_hash)
            if queue is None:
                if len(self._incoming) >= self.incoming_max_keys:
                    oldest = next(iter(self._incoming.values()))[-1]
                    raise RateLimitExceeded(math.ceil(oldest + self.incoming_window_seconds - now), "incoming")
                queue = deque()
                self._incoming[ip_hash] = queue
            while queue and queue[0] <= cutoff:
                queue.popleft()
            if len(queue) >= self.incoming_limit:
                retry = int(max(1, queue[0] + self.incoming_window_seconds - now))
                raise RateLimitExceeded(retry, "incoming")
            queue.append(now)
            self._incoming.move_to_end(ip_hash)

    def _prune_incoming(self, cutoff: float, limit: int) -> None:
        for _ in range(min(limit, len(self._incoming))):
            first = next(iter(self._incoming.values()))
            if first[-1] > cutoff:
                break
            self._incoming.popitem(last=False)

    def _expire(self, conn: sqlite3.Connection, now: float) -> None:
        # A short per-IP window must not erase the rolling global daily count.
        conn.execute("DELETE FROM rate_events WHERE created_at < ?", (now - max(self.window_seconds, 86400),))
        conn.execute("DELETE FROM rate_events WHERE status = 'pending' AND created_at < ?", (now - min(self.window_seconds, 600),))

    def cleanup(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._incoming_lock:
            self._prune_incoming(now - self.incoming_window_seconds, self.incoming_max_keys)
        with self._db_lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._expire(conn, now)
            conn.commit()

    def reserve(self, ip: str, now: float | None = None) -> Reservation:
        now = time.time() if now is None else now
        ip_hash = self.hash_ip(ip)
        window_cutoff = now - self.window_seconds
        with self._db_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                self._expire(conn, now)
                ip_count = conn.execute(
                    "SELECT COUNT(*) FROM rate_events WHERE ip_hash = ? AND created_at >= ?",
                    (ip_hash, window_cutoff),
                ).fetchone()[0]
                if ip_count >= self.max_requests:
                    oldest = conn.execute(
                        "SELECT MIN(created_at) FROM rate_events WHERE ip_hash = ? AND created_at >= ?",
                        (ip_hash, window_cutoff),
                    ).fetchone()[0]
                    conn.rollback()
                    raise RateLimitExceeded(int(max(1, oldest + self.window_seconds - now)), "ip")
                day_cutoff = now - 86400
                total = conn.execute(
                    "SELECT COUNT(*) FROM rate_events WHERE created_at >= ?",
                    (day_cutoff,),
                ).fetchone()[0]
                if total >= self.global_per_day:
                    oldest = conn.execute("SELECT MIN(created_at) FROM rate_events WHERE created_at >= ?", (day_cutoff,)).fetchone()[0]
                    conn.rollback()
                    raise RateLimitExceeded(int(max(1, oldest + 86400 - now)), "global")
                cursor = conn.execute(
                    "INSERT INTO rate_events(ip_hash, created_at, status) VALUES (?, ?, 'pending')",
                    (ip_hash, now),
                )
                conn.commit()
                return Reservation(int(cursor.lastrowid), ip_hash, now)
            except Exception:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def commit(self, reservation: Reservation) -> None:
        with self._db_lock, closing(self._connect()) as conn:
            conn.execute(
                "UPDATE rate_events SET status = 'accepted' WHERE id = ? AND status = 'pending'",
                (reservation.row_id,),
            )

    def release(self, reservation: Reservation) -> None:
        with self._db_lock, closing(self._connect()) as conn:
            conn.execute("DELETE FROM rate_events WHERE id = ? AND status = 'pending'", (reservation.row_id,))

    def close(self) -> None:
        """Compatibility hook for tests and graceful shutdown."""
        return None
