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
BUNDLED = Path(__file__).parent / "default_locales"
OPTIONAL_MESSAGE_KEYS = frozenset(load_yaml(BUNDLED / 'en.yaml')) - MESSAGE_KEYS


def normalize_language(language, languages, default):
    value = language.replace('_', '-').lower() if isinstance(language, str) else ''
    configured = {code.lower(): code for code in languages}
    return configured.get(value, configured.get(value.split('-')[0], default))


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
            fallback_file = BUNDLED / f"{language}.yaml"
            if not fallback_file.is_file():
                fallback_file = BUNDLED / f"{language.split('-')[0]}.yaml"
            fallback = load_yaml(fallback_file if fallback_file.is_file() else BUNDLED / 'en.yaml')
            for key in OPTIONAL_MESSAGE_KEYS:
                data.setdefault(key, fallback[key])
            self._messages[language] = data

    def get(self, key: str, language: str | None = None, **values: object) -> str:
        language = normalize_language(language, self._messages, self.default_language)
        return self._messages[language][key].format(**values)
