# Ubuntu Server 24.04 multi-instance deployment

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

Before upgrading this beta, stop the instance and back up the SQLite file.
The delivery table is migrated transactionally to support explicit manual
verification and released claims; other routing state is preserved. Existing
`delivered` claims with no saved Reply route are reclassified as
`verified_delivered_no_route`. Follow [operator recovery](recovery.md) for
unresolved claims after a restart.
