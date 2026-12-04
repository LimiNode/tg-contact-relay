"""Local progress checks and optional systemd notification, driven by the event loop."""
from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import socket
import sqlite3
import time
import logging
from . import __version__


def sd_notify(message: str) -> bool:
    address = os.getenv('NOTIFY_SOCKET', '')
    if not address or not hasattr(socket, 'AF_UNIX'):
        return False
    if address.startswith('@'):
        address = '\0' + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(message.encode(), address)
        return True
    except OSError:
        return False


@dataclass
class Progress:
    enabled: bool
    updated: float
    timeout: float
    state: str = 'starting'
    success: float | None = None
    last_poll: float | None = None

    def stale(self, now: float) -> bool:
        return self.enabled and now - self.updated > self.timeout


class RuntimeHealth:
    def __init__(self, settings):
        self.started = time.monotonic()
        self.settings = settings
        self.telegram = Progress(settings.telegram_polling_enabled, self.started, max(90, 3 * settings.request_timeout_seconds))
        self.email = Progress(settings.email_enabled, self.started, max(120, settings.email_poll_interval_seconds + 4 * settings.request_timeout_seconds))
        self.database_ok = True
        self.stopping = False
        self.version = __version__

    def progress(self, channel: str, *, success: bool | None = None, poll: bool = False):
        probe = getattr(self, channel)
        probe.updated = time.monotonic()
        if success is not None:
            probe.state = 'ok' if success else 'degraded'
            if success:
                probe.success = probe.updated
                if poll:
                    probe.last_poll = probe.updated

    async def pause(self, channel: str, seconds: float):
        # A known provider backoff is active waiting, not a hung I/O operation.
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.progress(channel)
            await asyncio.sleep(min(30, max(0, deadline - time.monotonic())))
        self.progress(channel)

    @property
    def live(self):
        now = time.monotonic()
        return not self.stopping and self.database_ok and not any(p.stale(now) for p in (self.telegram, self.email))

    @property
    def ready(self):
        now = time.monotonic()
        return self.live and all(not p.enabled or (p.state == 'ok' and p.last_poll is not None and now - p.last_poll <= p.timeout) for p in (self.telegram, self.email))

    def state(self, channel):
        probe = getattr(self, channel)
        now = time.monotonic()
        if not probe.enabled:
            return 'disabled'
        if probe.stale(now):
            return 'stale'
        if probe.state == 'ok':
            return 'starting' if probe.last_poll is None else 'degraded' if now - probe.last_poll > probe.timeout else 'ok'
        return probe.state

    def _database_check(self):
        try:
            uri = Path(self.settings.database_path).resolve().as_uri() + '?mode=ro'
            with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
                conn.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
            return True
        except (sqlite3.Error, OSError):
            return False

    def text(self, locales, language):
        def label(value):
            return locales.get('health_' + value, language)
        def age(value):
            return locales.get('health_never', language) if value is None else locales.get('health_age', language, seconds=max(0, int(time.monotonic() - value)))
        seconds = int(time.monotonic() - self.started)
        uptime = locales.get('health_uptime', language, days=seconds // 86400, hours=seconds // 3600 % 24, minutes=seconds // 60 % 60, seconds=seconds % 60)
        return locales.get('health_report', language, state=label('ok' if self.ready else 'degraded'), uptime=uptime,
            polling=label(self.state('telegram')), telegram_age=age(self.telegram.last_poll),
            http=label('ok' if self.settings.web_contact_api else 'disabled'), database=label('ok' if self.database_ok else 'degraded'),
            email=label(self.state('email')), email_age=age(self.email.last_poll), version=self.version)

    async def monitor(self, notify=None):
        try:
            usec = int(os.getenv('WATCHDOG_USEC', '0'))
            pid = int(os.getenv('WATCHDOG_PID', str(os.getpid())))
        except ValueError:
            usec, pid = 0, 0
        watchdog = usec > 0 and pid == os.getpid()
        interval = min(10, usec / 3_000_000) if watchdog else 10
        announced = False
        failure_since = None
        failure_announced = False
        while not self.stopping:
            self.database_ok = await asyncio.to_thread(self._database_check)
            if not announced:
                sd_notify('READY=1')
            if watchdog and self.live:
                sd_notify('WATCHDOG=1')
            now = time.monotonic()
            key = None
            if not announced:
                key = 'system_started'
                announced = True
            if not self.ready:
                failure_since = now if failure_since is None else failure_since
                if now - failure_since >= 120 and not failure_announced:
                    failure_announced = True
                    key = 'system_degraded'
            else:
                if failure_announced:
                    key = 'system_recovered'
                failure_since = None
                failure_announced = False
            if key and notify:
                try:
                    await asyncio.wait_for(notify(key), timeout=self.settings.request_timeout_seconds)
                except Exception as exc:
                    # Monitoring delivery must not become a second source of failure.
                    logging.getLogger(__name__).warning('System notification failed (%s)', type(exc).__name__)
            await asyncio.sleep(interval)
