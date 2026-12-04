"""Strict per-instance configuration; reading files never mutates process env."""
from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from dotenv import dotenv_values
import yaml
from .email_files import SUPPORTED_EXTENSIONS
from .contact_validation import DEFAULT_SOCIAL_PROFILES, SOCIAL_PROFILES


class ConfigError(ValueError):
    """A configuration error containing field names, never secret values."""


class _UniqueLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader: _UniqueLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise ConfigError("YAML keys must be unique strings")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"Required YAML file does not exist: {path.name}")
    try:
        data = yaml.load(path.read_text(encoding="utf-8-sig"), Loader=_UniqueLoader)
    except (yaml.YAMLError, UnicodeError) as exc:
        raise ConfigError(f"Invalid YAML: {path.name}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"YAML must contain a mapping: {path.name}")
    return data


_SCHEMA = {
    "instance": {"name"},
    "bot": {"name", "default_language", "languages", "profile"},
    "features": {"telegram_relay", "web_contact_api", "forum_topics", "attachments", "captcha", "email_relay"},
    "rate_limit": {"messages", "window_seconds", "daily_messages", "daily_window_seconds", "max_topic_creations", "topic_creation_window_seconds", "queue_limit"},
    "web_rate_limit": {"messages", "window_seconds", "global_per_day", "incoming_requests", "incoming_window_seconds"},
    "http": {"host", "port", "allowed_origins", "trusted_proxy_ips", "request_timeout_seconds", "max_request_bytes"},
    "captcha": {"expected_hostname", "expected_action"},
    "privacy": {"require_consent", "consent_version"},
    "storage": {"database"},
    "localization": {"directory"},
    "logging": {"level"},
    "email": {"imap", "folder", "poll_interval_seconds", "forward_attachments", "mark_as_read", "import_existing_messages", "max_message_bytes", "max_attachment_bytes", "forward_inline_images", "images_as_documents", "max_total_attachment_bytes", "max_attachment_count", "max_mime_parts", "allowed_extensions"},
    "notifications": {"delivery_ack"},
    "contact": {"validation"},
}
ENV_KEYS = {
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_ADMIN_CHAT_ID", "TELEGRAM_ADMIN_USER_IDS",
    "TELEGRAM_WEBSITE_TOPIC_ID", "TELEGRAM_SYSTEM_TOPIC_ID", "TURNSTILE_SECRET_KEY", "RATE_LIMIT_SECRET",
    "TELEGRAM_EMAIL_TOPIC_ID", "EMAIL_USERNAME", "EMAIL_APP_PASSWORD",
}


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a mapping")
    unknown = set(value) - _SCHEMA[name]
    if unknown:
        raise ConfigError(f"Unknown keys in {name}: {', '.join(sorted(unknown))}")
    return value


def _string(value: Any, key: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ConfigError(f"{key} must be a non-empty string")
    return value.strip()


def _positive(value: Any, key: str, *, maximum: int | None = None) -> int:
    if type(value) is not int or value <= 0 or (maximum is not None and value > maximum):
        raise ConfigError(f"{key} must be a positive integer" + (f" <= {maximum}" if maximum else ""))
    return value


def _boolean(value: Any, key: str) -> bool:
    if type(value) is not bool:
        raise ConfigError(f"{key} must be true or false")
    return value


def _strings(value: Any, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ConfigError(f"{key} must be a list of strings")
    result = tuple(item.strip() for item in value)
    if len(set(result)) != len(result):
        raise ConfigError(f"{key} must not contain duplicates")
    return result


def _id(value: str | None, key: str, *, negative: bool = False) -> int | None:
    if not value:
        return None
    try:
        result = int(value)
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"{key} must contain a Telegram integer ID") from exc
    if not -(2**63) < result < 2**63 or result == 0 or (negative and result >= 0) or (not negative and result < 0):
        raise ConfigError(f"{key} must contain a valid {'negative group' if negative else 'positive'} 64-bit ID")
    return result


def _path(value: Any, key: str, base: Path) -> str:
    result = Path(_string(value, key)).expanduser()
    return str(result if result.is_absolute() else (base / result).resolve())


@dataclass(frozen=True, slots=True)
class Settings:
    instance_name: str = "contact-relay"
    bot_name: str = "Contact Team"
    default_language: str = "en"
    languages: tuple[str, ...] = ("en", "ru")
    profile: dict[str, dict[str, str]] = field(default_factory=dict)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_admin_chat_id: str = ""
    telegram_admin_user_ids: tuple[int, ...] = ()
    telegram_website_topic_id: int | None = None
    telegram_system_topic_id: int | None = None
    telegram_polling_enabled: bool = False
    telegram_user_rate_limit: int = 10
    telegram_user_rate_window_seconds: int = 60
    telegram_user_daily_limit: int = 20
    telegram_user_daily_window_seconds: int = 86400
    telegram_user_minute_limit: int = 3
    telegram_user_minute_window_seconds: int = 60
    turnstile_secret_key: str = ""
    turnstile_expected_hostname: str = ""
    turnstile_expected_action: str = "contact"
    rate_limit_secret: str = ""
    rate_limit_max_requests: int = 3
    rate_limit_window_seconds: int = 86400
    global_rate_limit_per_day: int = 100
    incoming_rate_limit: int = 30
    incoming_rate_window_seconds: int = 60
    database_path: str = "./data/relay.sqlite3"
    locales_dir: str = str(Path(__file__).parent / "default_locales")
    allowed_origins: tuple[str, ...] = ()
    trusted_proxy_ips: tuple[str, ...] = ("127.0.0.1", "::1")
    host: str = "127.0.0.1"
    port: int = 8100
    log_level: str = "INFO"
    request_timeout_seconds: float = 10.0
    telegram_relay: bool = True
    web_contact_api: bool = True
    forum_topics: bool = True
    attachments: bool = True
    captcha_enabled: bool = True
    max_topic_creations: int = 10
    topic_creation_window_seconds: int = 60
    queue_limit: int = 100
    request_body_max_bytes: int = 16384
    email_enabled: bool = False
    email_imap_host: str = ""
    email_imap_port: int = 993
    email_username: str = ""
    email_app_password: str = ""
    telegram_email_topic_id: int | None = None
    email_folder: str = "INBOX"
    email_poll_interval_seconds: int = 60
    email_forward_attachments: bool = False
    email_mark_as_read: bool = False
    email_import_existing_messages: bool = False
    email_max_message_bytes: int = 5 * 1024 * 1024
    email_max_attachment_bytes: int = 2 * 1024 * 1024
    email_forward_inline_images: bool = False
    email_images_as_documents: bool = True
    email_max_total_attachment_bytes: int = 6 * 1024 * 1024
    email_max_attachment_count: int = 3
    email_max_mime_parts: int = 100
    email_allowed_extensions: tuple[str, ...] = ("txt",)
    require_consent: bool = False
    consent_version: str = ""
    delivery_ack_enabled: bool = True
    delivery_ack_user_enabled: bool = True
    delivery_ack_admin_enabled: bool = False
    delivery_ack_delete_after_seconds: int = 0
    delivery_ack_countdown: bool = False
    delivery_ack_countdown_interval_seconds: int = 2
    contact_validation_mode: str = "legacy"
    contact_allow_email: bool = True
    contact_social_profiles: tuple[str, ...] = DEFAULT_SOCIAL_PROFILES

    @classmethod
    def from_files(cls, config_path: str | Path, env_path: str | Path | None = None, *, environ: Mapping[str, str] | None = None, validate_locales: bool = True) -> "Settings":
        path = Path(config_path).expanduser().resolve()
        data = load_yaml(path)
        unknown = set(data) - set(_SCHEMA)
        if unknown:
            raise ConfigError("Unknown config sections: " + ", ".join(sorted(unknown)))
        sections = {name: _section(data, name) for name in _SCHEMA}
        base = path.parent
        file_env = Path(env_path).expanduser().resolve() if env_path is not None else base / ".env"
        env: dict[str, str] = {}
        if file_env.is_file():
            raw_env = dotenv_values(file_env, interpolate=False, encoding="utf-8-sig")
            unknown_env = set(raw_env) - ENV_KEYS
            if unknown_env:
                raise ConfigError("Unknown .env keys: " + ", ".join(sorted(unknown_env)))
            env.update({key: value or "" for key, value in raw_env.items()})
        elif env_path is not None:
            raise ConfigError("Explicit .env file does not exist")
        # Only explicit process variables override this instance's file; dotenv
        # values are never installed in os.environ for another instance to inherit.
        env.update({key: value for key, value in (os.environ if environ is None else environ).items() if key in ENV_KEYS})
        return cls._build(sections, env, base, validate_locales=validate_locales)

    @classmethod
    def _build(cls, s: dict[str, dict[str, Any]], env: Mapping[str, str], base: Path, *, validate_locales: bool) -> "Settings":
        instance, bot, f, rate, web, http, captcha, privacy, storage, localization, logging, email, notifications, contact = (s[key] for key in _SCHEMA)
        validation = contact.get("validation", {})
        if not isinstance(validation, dict) or set(validation) - {"mode", "allow_email", "social_profiles"}:
            raise ConfigError("contact.validation must be a mapping with known policy keys")
        contact_mode = _string(validation.get("mode", "legacy"), "contact.validation.mode")
        if contact_mode not in {"legacy", "strict"}:
            raise ConfigError("contact.validation.mode must be legacy or strict")
        contact_email = _boolean(validation.get("allow_email", True), "contact.validation.allow_email")
        contact_profiles = _strings(validation.get("social_profiles", list(DEFAULT_SOCIAL_PROFILES)), "contact.validation.social_profiles")
        if set(contact_profiles) - set(SOCIAL_PROFILES):
            raise ConfigError("contact.validation.social_profiles contains unsupported services")
        if contact_mode == "strict" and not contact_email and not contact_profiles:
            raise ConfigError("contact.validation must allow at least one contact method in strict mode")
        ack = notifications.get("delivery_ack", {})
        if not isinstance(ack, dict):
            raise ConfigError("notifications.delivery_ack must be a mapping")
        if set(ack) - {"enabled", "user_enabled", "admin_enabled", "delete_after_seconds", "countdown", "countdown_interval_seconds"}:
            raise ConfigError("Unknown keys in notifications.delivery_ack")
        delete_after = ack.get("delete_after_seconds", 0)
        if type(delete_after) is not int or not 0 <= delete_after <= 86400:
            raise ConfigError("notifications.delivery_ack.delete_after_seconds must be an integer from 0 to 86400")
        require_consent = _boolean(privacy.get("require_consent", False), "privacy.require_consent")
        consent_version = _string(privacy.get("consent_version", ""), "privacy.consent_version", allow_empty=not require_consent)
        if consent_version and not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", consent_version):
            raise ConfigError("privacy.consent_version must be an identifier of up to 64 ASCII characters")
        name = _string(instance.get("name", "contact-relay"), "instance.name")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name):
            raise ConfigError("instance.name must contain only letters, digits, hyphen and underscore")
        languages = _strings(bot.get("languages", ["en", "ru"]), "bot.languages")
        if not languages or any(not re.fullmatch(r"[a-z]{2}(?:-[A-Z]{2})?", value) for value in languages):
            raise ConfigError("bot.languages must contain valid language codes")
        default = _string(bot.get("default_language", "en"), "bot.default_language")
        if default not in languages:
            raise ConfigError("bot.default_language must be included in bot.languages")
        profile = bot.get('profile', {})
        if not isinstance(profile, dict):
            raise ConfigError('bot.profile must be a language mapping')
        for language, texts in profile.items():
            if language not in languages or not re.fullmatch(r'[a-z]{2}', language):
                raise ConfigError('bot.profile languages must be configured two-letter codes')
            limits = {'name': 64, 'short_description': 120, 'description': 512}
            if not isinstance(texts, dict) or set(texts) != set(limits):
                raise ConfigError('Each bot.profile language requires name, short_description and description')
            for key, limit in limits.items():
                value = texts[key]
                if not isinstance(value, str) or not value.strip() or len(value) > limit:
                    raise ConfigError(f'bot.profile.{language}.{key} must contain 1..{limit} characters')
        if profile and default not in profile:
            raise ConfigError('bot.profile must include the default language')
        features = {key: _boolean(f.get(key, key != "email_relay"), "features." + key) for key in _SCHEMA["features"]}
        email_enabled = features["email_relay"]
        if not features["telegram_relay"] and not features["web_contact_api"] and not email_enabled:
            raise ConfigError("Enable at least one communication feature")
        if features["telegram_relay"] and not features["forum_topics"]:
            raise ConfigError("features.telegram_relay requires features.forum_topics")
        if email_enabled and not features["forum_topics"]:
            raise ConfigError("features.email_relay requires features.forum_topics")
        imap = email.get("imap", {})
        if not isinstance(imap, dict):
            raise ConfigError("email.imap must be a mapping")
        if unknown_imap := set(imap) - {"host", "port", "tls"}:
            raise ConfigError("Unknown keys in email.imap: " + ", ".join(sorted(unknown_imap)))
        if not _boolean(imap.get("tls", True), "email.imap.tls"):
            raise ConfigError("email.imap.tls must be true; unencrypted IMAP is unsupported")
        email_host = _string(imap.get("host", ""), "email.imap.host", allow_empty=not email_enabled)
        if email_host and (len(email_host) > 253 or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", email_host)):
            raise ConfigError("email.imap.host must be a hostname without a URL, port or path")
        email_folder = _string(email.get("folder", "INBOX"), "email.folder")
        if any(not 32 <= ord(char) <= 126 for char in email_folder):
            raise ConfigError("email.folder must be printable ASCII (modified UTF-7 is accepted)")
        for key in ("EMAIL_USERNAME", "EMAIL_APP_PASSWORD"):
            value = env.get(key, "")
            if any(not 32 <= ord(char) <= 126 for char in value):
                raise ConfigError(f"{key} must be printable ASCII on one line")
        host = _string(http.get("host", "127.0.0.1"), "http.host")
        if host != "localhost":
            try:
                if not ipaddress.ip_address(host).is_loopback:
                    raise ValueError
            except ValueError as exc:
                raise ConfigError("http.host must be a loopback address or localhost") from exc
        origins = _strings(http.get("allowed_origins", []), "http.allowed_origins")
        for origin in origins:
            parsed = urlsplit(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
                raise ConfigError("http.allowed_origins must contain explicit HTTP(S) origins without paths")
        proxies = _strings(http.get("trusted_proxy_ips", ["127.0.0.1", "::1"]), "http.trusted_proxy_ips")
        for proxy in proxies:
            try:
                ipaddress.ip_network(proxy, strict=False)
            except ValueError as exc:
                raise ConfigError("http.trusted_proxy_ips must contain IP addresses or CIDR ranges") from exc
        timeout = http.get("request_timeout_seconds", 10)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 120:
            raise ConfigError("http.request_timeout_seconds must be a number between 0 and 120")
        ids_raw = env.get("TELEGRAM_ADMIN_USER_IDS", "")
        admin_ids = tuple(dict.fromkeys(_id(raw.strip(), "TELEGRAM_ADMIN_USER_IDS") for raw in ids_raw.split(",") if raw.strip()))
        admin_chat = _id(env.get("TELEGRAM_ADMIN_CHAT_ID"), "TELEGRAM_ADMIN_CHAT_ID", negative=True)
        website = _id(env.get("TELEGRAM_WEBSITE_TOPIC_ID"), "TELEGRAM_WEBSITE_TOPIC_ID")
        system = _id(env.get("TELEGRAM_SYSTEM_TOPIC_ID"), "TELEGRAM_SYSTEM_TOPIC_ID")
        email_topic = _id(env.get("TELEGRAM_EMAIL_TOPIC_ID"), "TELEGRAM_EMAIL_TOPIC_ID")
        topic_ids = [value for value in (website, system, email_topic) if value is not None]
        if len(set(topic_ids)) != len(topic_ids):
            raise ConfigError("TELEGRAM_WEBSITE_TOPIC_ID, TELEGRAM_SYSTEM_TOPIC_ID and TELEGRAM_EMAIL_TOPIC_ID must be different")
        level = _string(logging.get("level", "INFO"), "logging.level").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigError("logging.level is invalid")
        settings = cls(
            instance_name=name, bot_name=_string(bot.get("name", "Contact Team"), "bot.name"), languages=languages, default_language=default, profile=profile,
            telegram_bot_token=env.get("TELEGRAM_BOT_TOKEN", "").strip(), telegram_admin_chat_id=str(admin_chat) if admin_chat else "", telegram_admin_user_ids=admin_ids,
            telegram_website_topic_id=website, telegram_system_topic_id=system, telegram_polling_enabled=features["telegram_relay"],
            telegram_user_rate_limit=_positive(rate.get("messages", 10), "rate_limit.messages"),
            telegram_user_rate_window_seconds=_positive(rate.get("window_seconds", 60), "rate_limit.window_seconds"),
            telegram_user_daily_limit=_positive(rate.get("daily_messages", 20), "rate_limit.daily_messages"),
            telegram_user_daily_window_seconds=_positive(rate.get("daily_window_seconds", 86400), "rate_limit.daily_window_seconds"),
            telegram_user_minute_limit=_positive(rate.get("messages", 3), "rate_limit.messages"),
            telegram_user_minute_window_seconds=_positive(rate.get("window_seconds", 60), "rate_limit.window_seconds"),
            turnstile_secret_key=env.get("TURNSTILE_SECRET_KEY", "").strip(),
            turnstile_expected_hostname=_string(captcha.get("expected_hostname", ""), "captcha.expected_hostname", allow_empty=True),
            turnstile_expected_action=_string(captcha.get("expected_action", "contact"), "captcha.expected_action"),
            rate_limit_secret=env.get("RATE_LIMIT_SECRET", "").strip(),
            rate_limit_max_requests=_positive(web.get("messages", 3), "web_rate_limit.messages"),
            rate_limit_window_seconds=_positive(web.get("window_seconds", 86400), "web_rate_limit.window_seconds"),
            global_rate_limit_per_day=_positive(web.get("global_per_day", 100), "web_rate_limit.global_per_day"),
            incoming_rate_limit=_positive(web.get("incoming_requests", 30), "web_rate_limit.incoming_requests"),
            incoming_rate_window_seconds=_positive(web.get("incoming_window_seconds", 60), "web_rate_limit.incoming_window_seconds"),
            database_path=_path(storage.get("database", "data/relay.sqlite3"), "storage.database", base),
            locales_dir=_path(localization.get("directory", "locales"), "localization.directory", base),
            allowed_origins=origins, trusted_proxy_ips=proxies, host=host, port=_positive(http.get("port", 8100), "http.port", maximum=65535), log_level=level, request_timeout_seconds=float(timeout),
            telegram_relay=features["telegram_relay"], web_contact_api=features["web_contact_api"], forum_topics=features["forum_topics"], attachments=features["attachments"], captcha_enabled=features["captcha"],
            max_topic_creations=_positive(rate.get("max_topic_creations", 10), "rate_limit.max_topic_creations"), topic_creation_window_seconds=_positive(rate.get("topic_creation_window_seconds", 60), "rate_limit.topic_creation_window_seconds"),
            queue_limit=_positive(rate.get("queue_limit", 100), "rate_limit.queue_limit"), request_body_max_bytes=_positive(http.get("max_request_bytes", 16384), "http.max_request_bytes"),
            email_enabled=email_enabled, email_imap_host=email_host, email_imap_port=_positive(imap.get("port", 993), "email.imap.port", maximum=65535),
            email_username=env.get("EMAIL_USERNAME", "").strip(), email_app_password=env.get("EMAIL_APP_PASSWORD", ""), telegram_email_topic_id=email_topic,
            email_folder=email_folder, email_poll_interval_seconds=_positive(email.get("poll_interval_seconds", 60), "email.poll_interval_seconds"),
            email_forward_attachments=_boolean(email.get("forward_attachments", False), "email.forward_attachments"),
            email_mark_as_read=_boolean(email.get("mark_as_read", False), "email.mark_as_read"),
            email_import_existing_messages=_boolean(email.get("import_existing_messages", False), "email.import_existing_messages"),
            email_max_message_bytes=_positive(email.get("max_message_bytes", 5 * 1024 * 1024), "email.max_message_bytes", maximum=50 * 1024 * 1024),
            email_max_attachment_bytes=_positive(email.get("max_attachment_bytes", 2 * 1024 * 1024), "email.max_attachment_bytes", maximum=50 * 1024 * 1024),
            email_forward_inline_images=_boolean(email.get("forward_inline_images", False), "email.forward_inline_images"),
            email_images_as_documents=_boolean(email.get("images_as_documents", True), "email.images_as_documents"),
            email_max_total_attachment_bytes=_positive(email.get("max_total_attachment_bytes", 6 * 1024 * 1024), "email.max_total_attachment_bytes", maximum=50 * 1024 * 1024),
            email_max_attachment_count=_positive(email.get("max_attachment_count", 3), "email.max_attachment_count", maximum=100),
            email_max_mime_parts=_positive(email.get("max_mime_parts", 100), "email.max_mime_parts", maximum=500),
            email_allowed_extensions=_strings(email.get("allowed_extensions", ["txt"]), "email.allowed_extensions"),
            require_consent=require_consent, consent_version=consent_version,
            contact_validation_mode=contact_mode, contact_allow_email=contact_email, contact_social_profiles=contact_profiles,
            delivery_ack_enabled=_boolean(ack.get("enabled", True), "notifications.delivery_ack.enabled"),
            delivery_ack_user_enabled=_boolean(ack.get("user_enabled", True), "notifications.delivery_ack.user_enabled"),
            delivery_ack_admin_enabled=_boolean(ack.get("admin_enabled", False), "notifications.delivery_ack.admin_enabled"),
            delivery_ack_delete_after_seconds=delete_after,
            delivery_ack_countdown=_boolean(ack.get("countdown", False), "notifications.delivery_ack.countdown"),
            delivery_ack_countdown_interval_seconds=_positive(ack.get("countdown_interval_seconds", 2), "notifications.delivery_ack.countdown_interval_seconds", maximum=86400),
        )
        if settings.email_max_attachment_bytes > settings.email_max_message_bytes:
            raise ConfigError("email.max_attachment_bytes must not exceed email.max_message_bytes")
        if not settings.email_allowed_extensions or set(settings.email_allowed_extensions) - SUPPORTED_EXTENSIONS:
            raise ConfigError("email.allowed_extensions must contain supported lowercase file extensions")
        if validate_locales:
            from .locales import Locales
            Locales(settings.locales_dir, settings.languages, settings.default_language)
        return settings

    @classmethod
    def from_env(cls) -> "Settings":
        """Compatibility for ASGI imports/tests; CLI always requires an explicit file."""
        if path := os.getenv("TG_CONTACT_RELAY_CONFIG"):
            return cls.from_files(path, os.getenv("TG_CONTACT_RELAY_ENV"))
        return cls()

    def missing_secrets(self) -> tuple[str, ...]:
        required: dict[str, object] = {}
        if self.telegram_relay or self.web_contact_api or self.email_enabled:
            required.update(TELEGRAM_BOT_TOKEN=self.telegram_bot_token, TELEGRAM_ADMIN_CHAT_ID=self.telegram_admin_chat_id or self.telegram_chat_id)
        if self.telegram_relay and self.telegram_polling_enabled:
            required["TELEGRAM_ADMIN_USER_IDS"] = self.telegram_admin_user_ids
        if self.web_contact_api:
            required["RATE_LIMIT_SECRET"] = self.rate_limit_secret
            if self.forum_topics:
                required["TELEGRAM_WEBSITE_TOPIC_ID"] = self.telegram_website_topic_id
            if self.captcha_enabled:
                required.update(TURNSTILE_SECRET_KEY=self.turnstile_secret_key)
                if not self.turnstile_expected_hostname:
                    required["captcha.expected_hostname"] = ""
        if self.email_enabled:
            required.update(EMAIL_USERNAME=self.email_username, EMAIL_APP_PASSWORD=self.email_app_password.strip(), TELEGRAM_EMAIL_TOPIC_ID=self.telegram_email_topic_id)
        return tuple(key for key, value in required.items() if not value)

    @property
    def database_file(self) -> Path:
        return Path(self.database_path).expanduser()
