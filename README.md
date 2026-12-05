# Telegram Contact Relay

Optional [strict web reply-contact validation](docs/contact-validation.md) can be enabled per instance; existing configurations retain legacy behavior.

**English** · [Русский](README.ru.md)

A self-hosted contact relay that brings Telegram conversations, website inquiries, and incoming email into a unified Telegram forum inbox.

Version **0.1.2** · Python **3.12 / 3.13** · MIT · [Releases](https://github.com/LimiNode/tg-contact-relay/releases)

Use it for an independent developer, small project, or website that needs a shared inbox without a separate support dashboard. Each instance has its own bot, private administrative forum, configuration, localization, SQLite state and optional HTTP listener. The application is brand-neutral; lab-specific copy belongs to instance configuration.

## Message flow

```mermaid
flowchart LR
  User[Telegram visitor] <-->|Bot| Relay[Contact Relay]
  Web[Website form] -->|HTTPS API| Relay
  Mail[IMAP mailbox] -->|Verified TLS| Relay
  Relay <-->|Telegram replies| Dialog[One topic per dialog]
  Relay --> Website[Website topic]
  Relay --> Email[Email topic]
  Relay --> System[System topic]
```

Operators reply from a visitor's dialog topic; the visitor receives the reply in the private bot chat. Website and email topics collect incoming inquiries. Reply to web inquiries using the supplied contact details, and reply to email from your mail client: **SMTP replies are not implemented**.

## Features

- Two-way Telegram text and supported media, native albums, persistent Reply routes and a topic per conversation.
- Optional FastAPI `POST /api/v1/contact`, universal reply-contact field, configurable consent/version validation and Cloudflare Turnstile verification.
- Optional incoming IMAP over certificate-verified TLS, a separate Email topic and persistent UID-based deduplication. Existing-mail import and read marking are off by default.
- Bounded image, PDF, Office and text attachments; safe filenames, MIME/signature checks, inline images and replies to the parent email notice. No archive extraction, document execution, remote HTML-image loading or disk attachment archive.
- Independently enabled user/operator delivery acknowledgements; optional countdown and deletion of the acknowledgement only. Errors remain in the conversation.
- EN, RU, UK, BE, simplified ZH, DE, ES, Brazilian PT, JA and FR. Regional Telegram language codes are normalized; unknown languages use the instance default. Inquiry contents are not translated.
- Custom YAML locales and explicit, differential `--sync-profile` / `--dry-run`, with read-back verification of profile texts and scoped menus. Startup never rewrites the profile.
- Admin allowlist, contextual help, rate limits and bounded queues. Commands never grant authorization by appearing in a menu.
- Readiness, local liveness, system notices, supervised workers and optional systemd watchdog.

## Requirements and installation

Linux with systemd is the documented production deployment. Python 3.12 and 3.13 are tested in CI. Windows can run the Python service and tests; systemd/watchdog integration requires a compatible host. Use one polling process per bot token.

Install the tagged source or an attached wheel from [GitHub Releases](https://github.com/LimiNode/tg-contact-relay/releases). There is no claimed PyPI publication.

Version 0.1.2 excludes the OpenTelemetry API version incompatible with FastAPI
0.165.1. The Linux x86_64 example below uses the qualified Python 3.12 constraints;
use the matching file for Python 3.13. See [dependency qualification](docs/dependencies.md)
and [v0.1.2 notes](docs/releases/v0.1.2.md). Working v0.1.1 deployments with API
1.45.3 do not require an immediate update. Other platforms use ordinary package
resolution and require their own platform qualification.

```sh
git clone --branch v0.1.2 --depth 1 https://github.com/LimiNode/tg-contact-relay.git
cd tg-contact-relay
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -c requirements/runtime-linux-py3.12.txt .
cp examples/.env.example .env
chmod 600 .env
cp -r examples/locales ./locales
```

No test extras are needed to run the application. For an attached wheel, use `python -m pip install -c requirements/runtime-linux-py3.12.txt ./tg_contact_relay-0.1.2-py3-none-any.whl`; example configuration and deployment files are in the source archive/repository.

## Minimal Telegram instance

1. Create a bot with BotFather. Add it to a private supergroup with Forum Topics enabled and permission to post/manage topics.
2. Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_CHAT_ID` and comma-separated `TELEGRAM_ADMIN_USER_IDS` in `.env`. Leave unused optional values empty. Never put tokens in CLI arguments, reports or Git.
3. Save this as `config.yaml` beside `.env` and `locales/`:

```yaml
instance:
  name: example
bot:
  name: Contact Team
  default_language: en
  languages: [en, ru]
features:
  telegram_relay: true
  web_contact_api: false
  email_relay: false
  forum_topics: true
  attachments: true
  captcha: false
storage:
  database: data/relay.sqlite3
localization:
  directory: locales
```

```sh
tg-contact-relay --config config.yaml --check-config
tg-contact-relay --config config.yaml
```

Relative paths resolve beside the config file. For structural validation before entering secrets, use `--check-config --allow-missing-secrets`. The optional helper `scripts/get_chat_id.py` reads `getUpdates`; stop the service before using it so it does not compete with polling.

## Website and email setup

Start from [examples/config.example.yaml](examples/config.example.yaml) for a web-enabled instance. Configure an exact allowed origin, expected Turnstile hostname/action, the server-side secret, an HMAC rate-limit secret and a Website topic. Put HTTP behind HTTPS; trusted proxy addresses must be explicit. The API accepts `reply_contact` and retains compatibility with legacy `email` clients. Consent requirements are instance policy, not a claim of legal compliance. See [HTTP API](docs/http-api.md).

For mail, enable `features.email_relay`, configure IMAP and a separate Email topic, and enter credentials in `.env`. Use an app password where supported. Size/count/MIME limits and attachment forwarding are explicit settings. File checks are not an antivirus. An original email remains in the mailbox; large or unsupported files produce a notice. See [email providers and limits](docs/email.md).

## Commands, languages and acknowledgements

Visitors use `/start`, `/help`, `/ping`. Allowed operators additionally use `/health`, `/info`, `/ban`, `/unban`, `/close`, `/note`. Help/ping/health work in service topics; dialog-management commands work only in a user topic. Unknown commands are not forwarded as ordinary inquiries.

Enable any of the ten bundled languages in `bot.languages`. Instance files can override the standard YAML; new optional keys fall back to bundled translations. Language selection uses Telegram `language_code`, not a visitor's name, phone or IP. Profile synchronization is explicit:

```sh
tg-contact-relay --config config.yaml --sync-profile --dry-run
tg-contact-relay --config config.yaml --sync-profile
```

Only configured names, descriptions and menu scopes are changed. Username, avatar, welcome media and extra languages are preserved. See [localization](docs/localization.md).

`notifications.delivery_ack.enabled` is the master switch; `user_enabled` and `admin_enabled` independently select directions. Defaults preserve the previous user-only confirmation with no deletion. Set `delete_after_seconds: 10`, `countdown: true`, `countdown_interval_seconds: 2` for a short-lived notice. The operator's notice stays in the source topic. A successful album gets one acknowledgement after all required records are saved. Notification failures never downgrade delivered messages. Timers are bounded, best effort and cancelled at shutdown; they are not persisted.

## Delivery state and recovery

SQLite stores dialog routes, update/delivery identifiers and limits, not inquiry contents. Telegram retains the conversation; the mail provider retains original email. Exactly-once delivery **cannot** be guaranteed across arbitrary network failures.

Definite API refusals, uncertain results and partial albums have distinct notices in both directions. An uncertain result is not an invitation to resend blindly. Claims are reserved atomically and unresolved attempts are retained for manual reconciliation. A short album result does not invent source/destination ID pairs. Only definite 429 refusals use bounded retries.

```sh
tg-contact-relay-recover --database /path/to/relay.sqlite3 list
```

Stop the instance before changing state. After checking Telegram, `mark-delivered` records `verified_delivered_no_route`; it cannot restore a lost Reply mapping. `retry` records `released` and requires a **new** sender message; it does not replay the original. Website requests with uncertain transport results do not have a durable reconciliation journal; rate-limit records are not proof of receipt. See [recovery](docs/recovery.md) and [upgrade notes](docs/releases/v0.1.2.md).

## Operations, security and multiple instances

`/healthz` is readiness, including fresh completed polls and SQLite. Loopback-only `/livez` describes liveness/progress. Successful acknowledgement edits/deletions cannot refresh polling health. A known remote backoff can stay live while not ready. `/health` is operator-only.

The supported CLI supervises Telegram/IMAP/monitor tasks and exits nonzero on unexpected worker failure. The systemd template supplies restart limits; opt-in `Type=notify` / `WatchdogSec` detects stale progress or a blocked event loop. There is no heartbeat thread that masks a stalled worker. Keep detailed/local diagnostics behind the reverse proxy. See [deployment](docs/deployment.md).

Use separate `.env`, config, database, bot token and port per instance. Typical directories are `/etc/tg-contact-relay/<instance>/` and `/var/lib/tg-contact-relay/<instance>/`. Restrict file permissions, run as an unprivileged user, keep backups protected and never start two consumers for one token. No Redis, external database or monitoring stack is required. The watchdog cannot detect loss of the entire host from outside.

Use appropriate privacy notices and retention procedures for your instance. Do not log request/message bodies, contacts or secrets. API rate-limit IPs use keyed HMAC; reverse proxies and external providers have their own data handling. See [security and limitations](docs/security.md).

## Development and documentation

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

Tests use synthetic data and mocked providers. CI also builds wheel/sdist and checks clean runtime-only installs on Python 3.12/3.13. Detailed documents: [architecture](docs/architecture.md), [HTTP](docs/http-api.md), [email](docs/email.md), [localization](docs/localization.md), [deployment](docs/deployment.md), [recovery](docs/recovery.md), [changelog](CHANGELOG.md). The historical `v0.1.0-beta.1` prerelease/tag is preserved.

## Support the project

Contact Relay is developed as part of LimiNode Lab.

[Lab website](https://liminode.github.io/) · [Project page](https://liminode.github.io/projects/tg-contact-relay/) · [Example deployment](https://liminode.github.io/contact/)

If you find this project useful and would like to support its development, visit:

[Support LimiNode Lab](https://liminode.github.io/support/)
