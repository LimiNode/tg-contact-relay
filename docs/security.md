# Security and limitations

- Secrets and Telegram identifiers are read from `.env`, never from the site
  bundle or `config.yaml`.
- Admin actions require both the configured forum chat ID and an allowlisted
  administrator ID.
- Web IPs are stored only as HMAC digests; message contents are not persisted.
- The relay avoids blind retries after ambiguous Telegram sends. Exactly-once
  delivery cannot be guaranteed by the Bot API. Unresolved claims are listed
  by `tg-contact-relay-recover`; only an operator can mark one delivered or
  release it for a supervised retry.
- Media groups are copied with `copyMessages` without downloading files. A
  partial or skipped batch is recorded as unresolved and never mapped by
  guessing message pairs.
- SQLite is intended for independent low-volume instances.
