"""Explicit, differential Telegram profile/menu synchronization; no service startup writes."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from .commands import command_menus
from .locales import Locales


@dataclass
class Entry:
    label: str
    field: str
    desired: object
    arguments: dict
    changed: bool = False
    readable: bool = False


async def _call(method, **arguments):
    for attempt in range(3):
        try:
            return await method(**arguments)
        except TelegramRetryAfter as exc:
            if attempt == 2 or exc.retry_after > 30:
                raise
            await asyncio.sleep(exc.retry_after)


async def sync_profile(bot, settings, *, dry_run=False, output=print):
    """Return False for partial failures. Never include API exception text or secrets in output."""
    entries = []
    for language in ['', *settings.profile]:
        texts = settings.profile.get(language or settings.default_language, {})
        for field, value in texts.items():
            entries.append(Entry(f'{language or "default"}: {field}', field, value, {'language_code': language}))
    locales = Locales(settings.locales_dir, settings.languages, settings.default_language)
    for index, menu in enumerate(command_menus(settings, locales)):
        entries.append(Entry(f'{menu["language_code"] or "default"}: commands ({menu["scope"].type}, {index})',
                             'commands', menu['commands'], {key: value for key, value in menu.items() if key != 'commands'}))

    async def read(entry):
        result = await _call(getattr(bot, 'get_my_' + entry.field), **entry.arguments)
        return result if entry.field == 'commands' else getattr(result, entry.field)

    def matches(entry, current):
        if entry.field == 'commands':
            # API models carry a private Bot binding; compare only public menu fields.
            return [(c.command, c.description) for c in current] == [(c.command, c.description) for c in entry.desired]
        return current == entry.desired

    ok = True
    errors = (TelegramAPIError, OSError, asyncio.TimeoutError)
    # Read the complete plan before making any change. An unreadable field is never overwritten.
    for entry in entries:
        try:
            entry.changed = not matches(entry, await read(entry))
            entry.readable = True
            output(entry.label + (': would update' if entry.changed else ': unchanged'))
        except errors:
            ok = False
            output(entry.label + ': read failed')
    if dry_run:
        output('Dry run: no Telegram settings changed.')
        return ok
    for entry in entries:
        if not entry.readable:
            continue
        if entry.changed:
            try:
                result = await _call(getattr(bot, 'set_my_' + entry.field), **{**entry.arguments, entry.field: entry.desired})
                if result is not True:
                    ok = False
                    output(entry.label + ': update not acknowledged')
            except errors:
                ok = False
                output(entry.label + ': update failed')
        try:
            if not matches(entry, await read(entry)):
                ok = False
                output(entry.label + ': verification mismatch')
        except errors:
            ok = False
            output(entry.label + ': verification failed')
    output('Profile and command menus verified.' if ok else 'Synchronization incomplete; resolve failures and run again.')
    return ok
