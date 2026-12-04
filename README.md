# tg-contact-relay

Lightweight self-hosted Telegram contact relay with two-way messaging,
forum-based inbox, web API and multi-instance deployment.

The project is brand-neutral: each instance has its own bot token,
administrative forum, SQLite database, localization and HTTP port. It is
intended for several independent projects running from one installed codebase.
The code is MIT licensed.

Current release candidate: **v0.1.0-beta.1** (not yet published).

## Features

- One Telegram Forum Topic per private conversation.
- Bidirectional text and attachment delivery through `copyMessage`.
- Reply context preserved with persistent message routes.
- SQLite persistence for dialogs, routes, update de-duplication and limits.
- Optional FastAPI `POST /api/v1/contact` and `GET /healthz`.
- Server-side Turnstile validation for web forms.
- HMAC-hashed IP rate limits for the web API and per-user Telegram limits.
- Admin allowlist and `/info`, `/ban`, `/unban`, `/close` commands.
- Separate website and system topics.
- Optional inbound IMAP mail notifications in a separate Email topic, with
  app-password authentication and verified TLS. No SMTP replies are sent.
- YAML behavior configuration, environment-only secrets, and YAML locales.
- Contact notification labels and subject names are configurable in each
  locale file, including the language label shown in the Website topic.

Telegram user flood protection has two independent configurable windows:
`rate_limit.messages`/`window_seconds` (three messages per minute in the
example) and `rate_limit.daily_messages`/`daily_window_seconds` (twenty
messages per day in the example). When a user is limited, the bot reports the
remaining wait time. Operators can block and unblock a dialog with `/ban` and
`/unban` in its forum topic.

Media groups are copied with `copyMessages` without downloading files. If
Telegram skips an item, the whole batch is recorded as unresolved instead of
inventing message routes. Exactly-once delivery cannot be guaranteed across
an arbitrary network failure; the relay avoids blind retries and persists
enough delivery state to make normal restarts safe.

If a crash or transport failure leaves a delivery unresolved, inspect it with
`tg-contact-relay-recover --database /path/to/relay.sqlite3 list` (pay
attention to `sending` and `uncertain`). Stop the instance before changing a
record. After checking Telegram manually, `mark-delivered` records
`verified_delivered_no_route`: receipt is confirmed, but Reply context is not
restored. The `retry` action records `released`; ask the sender for a new
message, since the original is never replayed. See [the recovery workflow](docs/recovery.md).

The supported `tg-contact-relay` launcher aborts startup when Telegram
validation fails. Unexpected polling completion stops HTTP gracefully and
exits with code 1, so systemd `Restart=on-failure` can restart the instance.
Web-form requests with an uncertain outcome have no durable reconciliation
journal in this beta; rate-limit reservations are not delivery records.

## Quick start

```sh
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'
cp examples/.env.example .env
cp examples/config.example.yaml config.yaml
cp -r examples/locales ./locales
tg-contact-relay --check-config --config config.yaml
tg-contact-relay --config config.yaml
```

Secrets and Telegram IDs belong in `.env`; behavior, paths and features belong
in `config.yaml`. Never commit either file. A deployment can set
`TG_CONTACT_RELAY_ENV` and `TG_CONTACT_RELAY_CONFIG` to instance-specific
paths.

## Telegram setup

1. Create a bot with BotFather and keep its token in the instance `.env`.
2. Create a private supergroup, enable Forum Topics, and add the bot as an
   administrator with permission to post and manage topics.
3. Put the supergroup ID in `TELEGRAM_ADMIN_CHAT_ID` and allowlisted operator
   IDs in `TELEGRAM_ADMIN_USER_IDS`.
4. Create separate `Website` and `System` topics and set their IDs if the web
   API or startup notices are enabled.
5. Run one polling process for each bot token. Do not start a second consumer
   for the same token.

The helper `scripts/get_chat_id.py` reads `getUpdates` and prints IDs; it does
not create bots or change Telegram settings.

## Multiple instances

The application is deliberately stateless outside each configured SQLite
database. A typical host uses `/opt/tg-contact-relay` for the code,
`/etc/tg-contact-relay/<instance>/` for `.env` and `config.yaml`, and
`/var/lib/tg-contact-relay/<instance>/` for SQLite. See
[`deploy/systemd/tg-contact-relay@.service`](deploy/systemd/tg-contact-relay@.service)
and [`docs/deployment.md`](docs/deployment.md).

## Documentation

- [Architecture](docs/architecture.md)
- [Languages and explicit Telegram profile synchronization](docs/localization.md)
- [HTTP API](docs/http-api.md)
- [Inbound email and provider examples](docs/email.md)
- [Security and limitations](docs/security.md)
- [Operator recovery](docs/recovery.md)
- [Beta release notes](docs/releases/v0.1.0-beta.1.md)
- [Ubuntu multi-instance deployment](docs/deployment.md)
- [Русская документация](README.ru.md)

## Development

```sh
pip install -e '.[test]'
pytest -q
```

Tests use mocked Telegram and CAPTCHA clients. They never need real tokens or
an external VPS.
