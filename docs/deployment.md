# Ubuntu Server 24.04 multi-instance deployment

## Optional delivery acknowledgements

`notifications.delivery_ack` accepts `enabled` (default true),
`delete_after_seconds` (default 0, integer 0–86400), `countdown` (default false)
and `countdown_interval_seconds` (default 2, positive integer). Zero keeps the
notification in history. Existing configurations and locales keep working;
`delivered_countdown` is optional and has a RU/EN fallback with `{seconds}`.

Deletion and countdown edits run as bounded in-memory tasks, with at most
`rate_limit.queue_limit` active acknowledgement timers. At capacity, only the
new acknowledgement is skipped; message delivery still completes. Only the
bot's returned acknowledgement ID in the user's private chat is edited or
deleted. Telegram throttling may delay cleanup; API failures never downgrade
the delivered inquiry. Timers are cancelled before the bot session closes.
They are best effort and are not restored after a process restart.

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

Before upgrading this beta, stop the instance and back up the SQLite file.
Route columns and the delivery table are migrated in one transaction, with
schema version 1 recorded only after success. Existing `delivered` claims
without an explicit, exact source-chat/message/target-chat proof become
`verified_delivered_no_route`. This includes legacy Reply mappings that did
not store chat scope; those mappings and all claims are preserved. The upgrade
does not guess missing chat identities. Follow [operator recovery](recovery.md)
for unresolved claims after a restart. Back up before upgrading: downgrading
this schema to an older application version is not supported.
