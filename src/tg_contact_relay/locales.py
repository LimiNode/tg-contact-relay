"""Validated YAML message templates for each configured language."""
from __future__ import annotations

from pathlib import Path
from string import Formatter

from .config import ConfigError, load_yaml


MESSAGE_KEYS = frozenset({
    "hello", "help", "delivered", "blocked", "rate_limited", "delivery_failed", "unsupported_type", "unknown_command",
    "admin_banned", "admin_unbanned", "admin_closed", "admin_info", "admin_help", "admin_note_saved", "admin_delivery_failed", "admin_route_missing", "admin_reply_missing",
    "topic_name", "topic_header", "website_header", "system_started",
    "contact_title", "contact_subject", "contact_name", "contact_email", "contact_message", "contact_locale",
    "contact_subject_collaboration", "contact_subject_project", "contact_subject_research", "contact_subject_media",
    "contact_subject_support", "contact_subject_question", "contact_subject_other",
})
FIELDS = frozenset({"bot_name", "name", "number", "user_id", "status", "retry_after", "consent_version", "seconds", "state", "uptime", "polling", "telegram_age", "http", "database", "email", "email_age", "version", "days", "hours", "minutes"})
SERVICE_MESSAGES = {
    'en': {
        'ping': '✅ Bot is running.', 'user_help_title': '📖 Available commands', 'admin_help_title': '📖 Administration commands',
        'user_help_footer': 'Send a message or attachment to contact the lab.',
        'user_help_text_only': 'Send a text message to contact the lab.',
        'admin_help_context': 'Help, ping and health work in System, Website, Email and user topics. Management commands work only in a user dialog topic.',
        'dialog_only': '(dialog topic only)', 'command_context': 'This command is unavailable here. Use /help for the allowed contexts.',
        'command_start': 'Start a conversation', 'command_help': 'Show help', 'command_ping': 'Check the bot',
        'command_health': 'Show service health', 'command_info': 'Show dialog information', 'command_ban': 'Block this dialog',
        'command_unban': 'Unblock this dialog', 'command_close': 'Close this dialog', 'command_note': 'Leave an internal note',
        'health_report': 'Contact Relay — {state}\nUptime: {uptime}\nTelegram polling: {polling}\nLast successful Telegram poll: {telegram_age}\nHTTP API: {http}\nSQLite: {database}\nIMAP: {email}\nLast successful IMAP poll: {email_age}\nVersion: {version}',
        'health_uptime': '{days} d {hours} h {minutes} min {seconds} sec', 'health_age': '{seconds} sec ago', 'health_never': 'not yet',
        'health_ok': 'OK', 'health_disabled': 'disabled', 'health_starting': 'starting', 'health_degraded': 'degraded', 'health_stale': 'no progress',
        'system_degraded': '🟠 Contact Relay: prolonged channel or local component failure',
        'system_recovered': '🟢 Contact Relay: service readiness restored',
    },
    'ru': {
        'ping': '✅ Бот работает.', 'user_help_title': '📖 Доступные команды', 'admin_help_title': '📖 Команды управления',
        'user_help_footer': 'Отправьте сообщение или вложение, чтобы связаться с лабораторией.',
        'user_help_text_only': 'Отправьте текстовое сообщение, чтобы связаться с лабораторией.',
        'admin_help_context': 'Справка, ping и health доступны в System, Website, Email и пользовательских темах. Управление — только в теме пользовательского диалога.',
        'dialog_only': '(только в теме диалога)', 'command_context': 'Эта команда здесь недоступна. Допустимые контексты перечислены в /help.',
        'command_start': 'Начать общение', 'command_help': 'Показать справку', 'command_ping': 'Проверить работу бота',
        'command_health': 'Диагностика службы', 'command_info': 'Сведения о диалоге', 'command_ban': 'Заблокировать диалог',
        'command_unban': 'Разблокировать диалог', 'command_close': 'Закрыть диалог', 'command_note': 'Внутренняя заметка',
        'health_report': 'Contact Relay — {state}\nВремя работы: {uptime}\nTelegram polling: {polling}\nПоследний успешный опрос Telegram: {telegram_age}\nHTTP API: {http}\nSQLite: {database}\nIMAP: {email}\nПоследний успешный опрос IMAP: {email_age}\nВерсия: {version}',
        'health_uptime': '{days} д. {hours} ч. {minutes} мин. {seconds} сек.', 'health_age': '{seconds} сек. назад', 'health_never': 'ещё не было',
        'health_ok': 'OK', 'health_disabled': 'отключён', 'health_starting': 'запускается', 'health_degraded': 'сбой', 'health_stale': 'нет прогресса',
        'system_degraded': '🟠 Contact Relay: длительный сбой канала или локального компонента',
        'system_recovered': '🟢 Contact Relay: готовность службы восстановлена',
    },
}
OPTIONAL_MESSAGE_KEYS = frozenset({"contact_reply_contact", "contact_consent", "delivered_countdown"}) | SERVICE_MESSAGES['en'].keys()


class Locales:
    def __init__(self, directory: str | Path, languages: tuple[str, ...], default_language: str) -> None:
        if not languages or default_language not in languages:
            raise ConfigError("The default language must be configured")
        self.default_language = default_language
        self._messages: dict[str, dict[str, str]] = {}
        root = Path(directory)
        formatter = Formatter()
        for language in languages:
            if not language or Path(language).name != language:
                raise ConfigError("Invalid language code")
            data = load_yaml(root / f"{language}.yaml")
            if missing := MESSAGE_KEYS - set(data):
                raise ConfigError(f"Missing locale keys in {language}: {', '.join(sorted(missing))}")
            if unknown := set(data) - MESSAGE_KEYS - OPTIONAL_MESSAGE_KEYS:
                raise ConfigError(f"Unknown locale keys in {language}: {', '.join(sorted(unknown))}")
            for key, template in data.items():
                if not isinstance(template, str) or not template.strip():
                    raise ConfigError(f"Locale {language}.{key} must be a non-empty string")
                try:
                    for _, field, spec, conversion in formatter.parse(template):
                        if field is not None and (field not in FIELDS or conversion or "{" in spec or "}" in spec):
                            raise ConfigError(f"Unsupported placeholder in {language}.{key}")
                        if field is not None:
                            format(1 if field in {"number", "user_id", "seconds", "days", "hours", "minutes"} else "value", spec)
                except (ValueError, TypeError) as exc:
                    raise ConfigError(f"Invalid template in {language}.{key}") from exc
            data.setdefault("contact_reply_contact", "Контакт для ответа" if language.split("-")[0] == "ru" else "Contact information")
            data.setdefault("delivered_countdown", "Удаление через {seconds} сек." if language.split("-")[0] == "ru" else "Deleting in {seconds} sec.")
            data.setdefault("contact_consent", "Согласие на обработку данных получено. Версия документа {consent_version}." if language.split("-")[0] == "ru" else "Consent to data processing received. Document version {consent_version}.")
            for key, value in SERVICE_MESSAGES['ru' if language.split('-')[0] == 'ru' else 'en'].items():
                data.setdefault(key, value)
            self._messages[language] = data

    def get(self, key: str, language: str | None = None, **values: object) -> str:
        language = language if language in self._messages else self.default_language
        return self._messages[language][key].format(**values)
