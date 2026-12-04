# Ubuntu Server 24.04 multi-instance deployment

## Progress checks and optional systemd watchdog

The supported CLI runs one shared lifecycle in HTTP, Telegram-only and email-only
modes. `/healthz` is readiness: an unavailable dependency returns 503. `/livez`
is local liveness; do not expose it or detailed diagnostics through a public
reverse proxy. `/health` is restricted to allowlisted operators in the configured
administrative group. It shows uptime, component status, last successful polling
ages and the installed package version, without IDs, paths or credentials.

`/ping` and `/help` run before dialog creation and do not consume inquiry quotas.
They have a separate bounded limit of ten commands per chat/user per minute.
`/help`, `/ping` and `/health` work in reserved service topics. Dialog management
commands remain limited to user topics. One registry drives help, context checks
and localized Telegram menus; administrative menus use explicit chat-member scopes.
Menus never grant authorization. New locale keys are optional for old instances.
Profile and menu changes require explicit `--sync-profile`; service startup never
writes them. Preview with `--dry-run`, then apply and verify. See [localization](localization.md).

To enable watchdog, install this override for a tested instance:

```ini
[Service]
Type=notify
NotifyAccess=main
WatchdogSec=120s
WatchdogSignal=SIGKILL
Restart=always
RestartSec=5s
TimeoutStartSec=180s
TimeoutStopSec=30s
LimitCORE=0
```

The template limits rapid starts to five per 300 seconds. A deliberate
`systemctl stop` stays stopped. After hitting a start limit, fix the cause and
use `systemctl reset-failed` before starting. Keep rollback code/configuration
and a consistent SQLite backup; never clear delivery claims to recover service.

READY means local startup completed, not that remote services are available.
An event-loop task sends watchdog signals only while SQLite checks and enabled
worker progress remain fresh. Successful empty long polls count as progress.
Telegram freshness allows at least 90 seconds; IMAP allows at least 120 seconds
and expands for the configured idle interval/timeouts. A stalled worker stops
signals after that budget; systemd then enforces WatchdogSec. A blocked event
loop stops them immediately. Known Telegram backoff and failed network attempts
remain live, while readiness is degraded. There is no independent heartbeat
thread that could mask a stuck loop. Network failure at startup retries without
rapid process restarts; invalid credentials/configuration still fail startup.

System notices describe startup, failure lasting at least 120 seconds and
recovery. They are emitted on state transitions; notification errors neither
stop the relay nor create a repeated alert loop. Core dumps are disabled to
avoid persisting in-memory messages or secrets. This cannot detect loss of the
entire VPS or its network from outside.

## Optional delivery acknowledgements

`notifications.delivery_ack` accepts `enabled` (default true, the master switch),
`user_enabled` (default true) and `admin_enabled` (default false),
`delete_after_seconds` (default 0, integer 0–86400), `countdown` (default false)
and `countdown_interval_seconds` (default 2, positive integer). Zero keeps the
notification in history. Existing configurations and locales keep working;
`delivered_countdown` is optional and falls back to the bundled locale with `{seconds}`.

Old configurations keep the previous user-only behavior. Enable both directions
with `enabled: true`, `user_enabled: true`, `admin_enabled: true`. They share the
countdown/deletion settings. Confirmation is sent only after every API result
and required route/delivery record has been saved. A successful album gets one
confirmation. Replayed updates do not send the reply or its acknowledgement again.

Deletion and countdown edits run as bounded in-memory tasks, with at most
`rate_limit.queue_limit` active acknowledgement timers. At capacity, only the
new acknowledgement is skipped; message delivery still completes. Only the
bot's returned acknowledgement ID in the user's private chat or originating
administrative topic is edited or deleted. Telegram throttling may delay cleanup; API failures never downgrade
the delivered inquiry. Timers are cancelled before the bot session closes.
They are best effort and are not restored after a process restart.

Operator errors remain in the originating topic and do not enter the deletion
timer. Local blocked-dialog and unsupported-type checks are explicit. Definite
API refusals use `admin_delivery_failed`; network/server/unknown outcomes use
`admin_delivery_uncertain`. A short `copyMessages` result uses
`admin_delivery_partial` when at least one item was confirmed and the failure
message when none was copied. No routes are guessed for a partial album.
Required SQLite-write failures prevent a success acknowledgement and are reported
as uncertain; already delivered claims are preserved. Notification failures never
change these outcomes. Errors are shown even when success acknowledgements are off.

The existing conservative SQLite quarantine is unchanged: failed or uncertain
attempts retain claims and require manual reconciliation. No new state or queue
is introduced, and no uncertain delivery is retried automatically. Only Telegram's
definite 429 refusals use the existing bounded backoff retries. Custom locale files
keep their existing `admin_delivery_failed`; the new keys have bundled fallbacks.

Install the code once under `/opt/tg-contact-relay` and create a Python 3.12
virtual environment. Store each instance's `.env` and `config.yaml` under
`/etc/tg-contact-relay/<instance>/`, with `.env` mode `0600`, and its SQLite
database under `/var/lib/tg-contact-relay/<instance>/`.

The template unit selects those paths from `%i`:

```sh
sudo systemctl enable --now tg-contact-relay@liminode
sudo systemctl enable --now tg-contact-relay@workshop
```

Run each bot token in one process only. Bind HTTP to localhost and terminate
HTTPS in a reverse proxy. Back up SQLite while the instance is stopped;
restore ownership and permissions before restarting. No Docker, Redis,
PostgreSQL or production deployment is required.

Use the supplied `tg-contact-relay` CLI in the systemd unit. It aborts failed
Telegram startup and exits with code 1 after an unexpected polling stop or
exception, closing the HTTP listener, Telegram session and database lock.
`Restart=on-failure` then restarts the instance. A normal shutdown is not
reported as a polling failure. Directly hosting `tg_contact_relay.main:app`
without the CLI requires your own equivalent server supervision.

Optional IMAP ingress uses the same process, database lock and graceful
shutdown. Set `features.email_relay: true`, supply the mailbox credentials and a
separate Email topic ID in `.env`, then follow [email setup](email.md).
Temporary IMAP failures reconnect without restarting the HTTP app; an
unexpected email worker exit stops the CLI with a nonzero result. An
email-only instance opens no HTTP listener and needs no public port.

Before upgrading from the historical beta, stop the instance and back up the SQLite file.
Route columns and the delivery table are migrated in one transaction, with
schema version 1 recorded only after success. Existing `delivered` claims
without an explicit, exact source-chat/message/target-chat proof become
`verified_delivered_no_route`. This includes legacy Reply mappings that did
not store chat scope; those mappings and all claims are preserved. The upgrade
does not guess missing chat identities. Follow [operator recovery](recovery.md)
for unresolved claims after a restart. Back up before upgrading: downgrading
this schema to an older application version is not supported.
