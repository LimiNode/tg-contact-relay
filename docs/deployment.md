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
