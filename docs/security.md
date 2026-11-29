# Security and limitations

- Secrets and Telegram identifiers are read from `.env`, never from the site
  bundle or `config.yaml`.
- Admin actions require both the configured forum chat ID and an allowlisted
  administrator ID.
- Web IPs are stored only as HMAC digests; message contents are not persisted.
- The relay avoids blind retries after ambiguous Telegram sends. Exactly-once
  delivery cannot be guaranteed by the Bot API.
- Media groups are copied item by item without downloading files; Telegram may
  display them as separate messages.
- SQLite is intended for independent low-volume instances.
