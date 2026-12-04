"""One small command registry for context checks, help and Telegram menus."""
from dataclasses import dataclass
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChatMember, BotCommandScopeDefault


@dataclass(frozen=True)
class Command:
    name: str
    admin: bool
    contexts: frozenset[str]


COMMANDS = (
    Command('start', False, frozenset({'private'})),
    Command('help', False, frozenset({'private', 'system', 'dialog'})),
    Command('ping', False, frozenset({'private', 'system', 'dialog'})),
    Command('health', True, frozenset({'system', 'dialog'})),
    *(Command(name, True, frozenset({'dialog'})) for name in ('info', 'ban', 'unban', 'close', 'note')),
)
BY_NAME = {command.name: command for command in COMMANDS}


def available(settings, admin=False):
    return [c for c in COMMANDS if settings.telegram_relay and (admin or not c.admin)]


def help_text(settings, locales, language, *, admin=False):
    lines = [locales.get('admin_help_title' if admin else 'user_help_title', language)]
    for command in available(settings, admin):
        if admin and command.name == 'start':
            continue
        suffix = ' ' + locales.get('dialog_only', language) if command.contexts == {'dialog'} else ''
        lines.append('/' + command.name + ' — ' + locales.get('command_' + command.name, language) + suffix)
    footer = 'admin_help_context' if admin else 'user_help_footer' if settings.attachments else 'user_help_text_only'
    lines.append(locales.get(footer, language))
    return '\n'.join(lines)


def command_menus(settings, locales):
    # Menus help discover commands; handlers still enforce the allowlist and context.
    for language in ['', *settings.languages]:
        lang = language or settings.default_language
        user = [BotCommand(command=c.name, description=locales.get('command_' + c.name, lang)[:256]) for c in available(settings)]
        yield dict(commands=user, scope=BotCommandScopeDefault(), language_code=language)
        yield dict(commands=user, scope=BotCommandScopeAllPrivateChats(), language_code=language)
        admin = [BotCommand(command=c.name, description=locales.get('command_' + c.name, lang)[:256]) for c in available(settings, True) if c.name != 'start']
        for user_id in settings.telegram_admin_user_ids:
            yield dict(commands=admin, scope=BotCommandScopeChatMember(chat_id=int(settings.telegram_admin_chat_id), user_id=user_id), language_code=language)


async def register_commands(bot, settings, locales, *, setter=None):
    setter = setter or bot.set_my_commands
    for menu in command_menus(settings, locales):
        await setter(**menu)
