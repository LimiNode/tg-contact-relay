from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import shutil

import pytest
import yaml

from tg_contact_relay import cli
from tg_contact_relay.config import ConfigError, ENV_KEYS, Settings
from tg_contact_relay.locales import Locales


@pytest.fixture
def instance(tmp_path, monkeypatch):
    for key in ENV_KEYS | {"TG_CONTACT_RELAY_CONFIG", "TG_CONTACT_RELAY_ENV"}:
        monkeypatch.delenv(key, raising=False)
    source = Path(__file__).parents[1] / "examples"
    root = tmp_path / "instance"
    root.mkdir()
    shutil.copytree(source / "locales", root / "locales")
    shutil.copyfile(source / "config.example.yaml", root / "config.yaml")
    return root


def update_config(instance: Path, section: str, key: str, value) -> None:
    path = instance / "config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data.setdefault(section, {})[key] = value
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_strict_files_and_relative_paths(instance, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = Settings.from_files(instance / "config.yaml", environ={})
    assert settings.database_file == instance / "data" / "relay.sqlite3"
    assert Path(settings.locales_dir) == instance / "locales"
    assert settings.bot_name == "Contact Team"
    assert settings.telegram_polling_enabled is True
    assert "TELEGRAM_BOT_TOKEN" in settings.missing_secrets()


@pytest.mark.parametrize("section,key,value", [
    ("http", "port", 0), ("http", "port", True), ("http", "port", "8100"),
    ("http", "host", "0.0.0.0"), ("http", "request_timeout_seconds", -1),
    ("features", "attachments", "false"), ("features", "typo", True),
    ("bot", "languages", "ru"), ("bot", "languages", ["../../secret"]),
    ("bot", "default_language", "de"), ("rate_limit", "messages", -5),
    ("http", "allowed_origins", ["*"]), ("http", "trusted_proxy_ips", ["any"]),
    ("features", "forum_topics", False),
])
def test_bad_yaml_values_rejected(instance, section, key, value):
    update_config(instance, section, key, value)
    with pytest.raises(ConfigError):
        Settings.from_files(instance / "config.yaml", environ={})


def test_missing_and_duplicate_config_files_are_rejected(instance):
    with pytest.raises(ConfigError, match="does not exist"):
        Settings.from_files(instance / "missing.yaml", environ={})
    (instance / "config.yaml").write_text("features:\n  telegram_relay: true\n  telegram_relay: false\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unique"):
        Settings.from_files(instance / "config.yaml", environ={})


def test_dotenv_files_do_not_mutate_env_or_cross_instances(instance, tmp_path, monkeypatch):
    other = tmp_path / "other"
    shutil.copytree(instance, other)
    (instance / ".env").write_text("TELEGRAM_BOT_TOKEN=first-instance-only\nTELEGRAM_ADMIN_CHAT_ID=-1001\n", encoding="utf-8")
    (other / ".env").write_text("TELEGRAM_BOT_TOKEN=second-instance-only\nTELEGRAM_ADMIN_CHAT_ID=-1002\n", encoding="utf-8")
    a = Settings.from_files(instance / "config.yaml", environ={})
    b = Settings.from_files(other / "config.yaml", environ={})
    assert a.telegram_bot_token == "first-instance-only"
    assert b.telegram_bot_token == "second-instance-only"
    assert a.telegram_admin_chat_id != b.telegram_admin_chat_id
    assert a.database_file != b.database_file
    import os
    assert "TELEGRAM_BOT_TOKEN" not in os.environ
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "explicit-process-override")
    assert Settings.from_files(instance / "config.yaml").telegram_bot_token == "explicit-process-override"
    assert Settings.from_files(instance / "config.yaml", environ={}).telegram_bot_token == "first-instance-only"


def test_dotenv_bad_ids_and_unknown_keys_do_not_disclose_values(instance):
    (instance / ".env").write_text("TELEGRAM_ADMIN_CHAT_ID=do-not-print-me\n", encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        Settings.from_files(instance / "config.yaml", environ={})
    assert "TELEGRAM_ADMIN_CHAT_ID" in str(exc.value)
    assert "do-not-print-me" not in str(exc.value)
    (instance / ".env").write_text("TELEGRAM_BOT_TOKN=do-not-print-me\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="Unknown .env keys"):
        Settings.from_files(instance / "config.yaml", environ={})


def test_conditional_secrets_and_topic_ids(instance):
    update_config(instance, "features", "web_contact_api", False)
    settings = Settings.from_files(instance / "config.yaml", environ={})
    assert set(settings.missing_secrets()) == {"TELEGRAM_BOT_TOKEN", "TELEGRAM_ADMIN_CHAT_ID", "TELEGRAM_ADMIN_USER_IDS"}
    update_config(instance, "features", "web_contact_api", True)
    settings = Settings.from_files(instance / "config.yaml", environ={})
    assert "TURNSTILE_SECRET_KEY" in settings.missing_secrets()
    assert "RATE_LIMIT_SECRET" in settings.missing_secrets()
    assert "TELEGRAM_WEBSITE_TOPIC_ID" in settings.missing_secrets()
    with pytest.raises(ConfigError, match="different"):
        Settings.from_files(instance / "config.yaml", environ={"TELEGRAM_WEBSITE_TOPIC_ID": "33", "TELEGRAM_SYSTEM_TOPIC_ID": "33"})


def test_localization_validation_and_language_fallback(instance):
    locales = Locales(instance / "locales", ("en", "ru"), "en")
    assert "A Team" in locales.get("hello", "de", bot_name="A Team")
    assert "Привет" in locales.get("hello", "ru", bot_name="A Team")
    path = instance / "locales" / "en.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["hello"] = "{bot_name.__class__}"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError, match="template|placeholder"):
        Settings.from_files(instance / "config.yaml", environ={})
    path.unlink()
    with pytest.raises(ConfigError, match="does not exist"):
        Settings.from_files(instance / "config.yaml", environ={})


def test_cli_structure_and_secret_checks_do_not_print_values(instance, capsys):
    (instance / ".env").write_text("TELEGRAM_BOT_TOKEN=secret-must-not-be-printed\n", encoding="utf-8")
    cli.main(["--config", str(instance / "config.yaml"), "--check-config", "--allow-missing-secrets"])
    output = capsys.readouterr().out
    assert "structure and locales OK" in output
    assert "secret-must-not-be-printed" not in output
    with pytest.raises(SystemExit) as exc:
        cli.main(["--config", str(instance / "config.yaml"), "--check-config"])
    assert "TELEGRAM_ADMIN_CHAT_ID" in str(exc.value)
    assert "secret-must-not-be-printed" not in str(exc.value)


def test_cli_telegram_only_mode_opens_no_http_listener(instance, monkeypatch):
    update_config(instance, "features", "web_contact_api", False)
    (instance / ".env").write_text("TELEGRAM_BOT_TOKEN=fake-token\nTELEGRAM_ADMIN_CHAT_ID=-1001\nTELEGRAM_ADMIN_USER_IDS=42\n", encoding="utf-8")
    called = []
    async def fake_polling(settings):
        called.append(settings)
    def no_http(*args, **kwargs):
        pytest.fail("Telegram-only instance tried to open an HTTP listener")
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", no_http)
    monkeypatch.setattr(cli, "run_telegram", fake_polling)
    cli.main(["--config", str(instance / "config.yaml")])
    assert len(called) == 1 and called[0].web_contact_api is False
