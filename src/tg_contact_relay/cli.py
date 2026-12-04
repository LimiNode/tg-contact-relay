"""Command line entry point for one isolated relay instance."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
from collections.abc import Sequence

from .config import ConfigError, Settings
from . import __version__


async def run_telegram(settings: Settings) -> None:
    await run_workers_without_http(settings)


async def run_workers_without_http(settings: Settings) -> None:
    """Use the same worker lifecycle in Telegram/email-only deployments."""
    from .main import create_app

    failed = asyncio.Event()
    app = create_app(settings, on_polling_failure=failed.set, on_email_failure=failed.set)
    async with app.router.lifespan_context(app):
        await failed.wait()
        raise RuntimeError("A communication worker stopped unexpectedly")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run one tg-contact-relay instance")
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    parser.add_argument("--config", default=os.getenv("TG_CONTACT_RELAY_CONFIG", "config.yaml"), help="Instance YAML file")
    parser.add_argument("--env", "--env-file", dest="env_path", default=os.getenv("TG_CONTACT_RELAY_ENV"), help="Secrets file (default: .env next to config)")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check-config", action="store_true", help="Validate settings and locales without network access")
    action.add_argument("--sync-profile", action="store_true", help="Explicitly synchronize Telegram profile and command menus")
    parser.add_argument("--dry-run", action="store_true", help="With --sync-profile, read and preview differences without writes")
    parser.add_argument("--allow-missing-secrets", action="store_true", help="With --check-config, validate structure before filling secrets")
    args = parser.parse_args(argv)
    if args.allow_missing_secrets and not args.check_config:
        parser.error("--allow-missing-secrets requires --check-config")
    if args.dry_run and not args.sync_profile:
        parser.error("--dry-run requires --sync-profile")
    try:
        settings = Settings.from_files(args.config, args.env_path)
    except (ConfigError, OSError) as exc:
        raise SystemExit(f"Configuration error: {exc}") from None
    missing = (("TELEGRAM_BOT_TOKEN",) if not settings.telegram_bot_token else ()) if args.sync_profile else settings.missing_secrets()
    if missing and not args.allow_missing_secrets:
        raise SystemExit("Missing required settings: " + ", ".join(missing))
    if args.check_config:
        print(f"Configuration structure and locales OK for {settings.instance_name}")
        if missing:
            print("Still required before startup: " + ", ".join(missing))
        return
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # HTTP client INFO logs include Telegram URLs containing the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    if args.sync_profile:
        from aiogram import Bot
        from .profile import sync_profile

        async def synchronize():
            bot = Bot(settings.telegram_bot_token)
            try:
                return await sync_profile(bot, settings, dry_run=args.dry_run)
            finally:
                await bot.session.close()

        if not asyncio.run(synchronize()):
            raise SystemExit(1)
        return
    # Pass settings directly; no os.environ mutations can leak one instance's
    # dotenv values into another instance constructed in this Python process.
    if settings.web_contact_api:
        import uvicorn
        from .main import create_app

        polling_failed = False

        def stop_after_polling_failure() -> None:
            nonlocal polling_failed
            polling_failed = True
            server.should_exit = True

        app = create_app(settings, on_polling_failure=stop_after_polling_failure, on_email_failure=stop_after_polling_failure)
        server = uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower(), proxy_headers=False, access_log=False))
        server.run()
        if polling_failed or not server.started:
            raise SystemExit(1)
    else:
        if settings.email_enabled:
            asyncio.run(run_workers_without_http(settings))
        else:
            asyncio.run(run_telegram(settings))


if __name__ == "__main__":
    main()
