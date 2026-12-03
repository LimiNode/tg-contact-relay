# Security and limitations

- Secrets and Telegram identifiers are read from `.env`, never from the site
  bundle or `config.yaml`.
- Admin actions require both the configured forum chat ID and an allowlisted
  administrator ID.
- Web IPs are stored only as HMAC digests; message contents are not persisted.
- The relay avoids blind retries after ambiguous Telegram sends. Exactly-once
  delivery cannot be guaranteed by the Bot API. Unresolved claims are listed
  by `tg-contact-relay-recover`; manual confirmation is explicitly recorded
  without a restored Reply route. Recovery mutations require the service's
  process lock, so stop the instance before resolving a claim.
- Media groups are copied with `copyMessages` without downloading files. A
  partial or skipped batch is recorded as unresolved and never mapped by
  guessing message pairs.
- SQLite is intended for independent low-volume instances.
- HTTP inquiries have no durable reconciliation journal in this beta.
  A retained rate-limit slot is not a delivery record or proof of receipt.
- Incoming HMAC keys are bounded to 10,000 and expire after inactivity. A full
  map rejects new keys rather than evicting an active limit. Background cleanup
  runs every 30 seconds; SQLite events remain for the longer of the per-IP
  window and rolling global day. No message content is added for this cleanup.
- Configure `privacy.require_consent` and `privacy.consent_version` where needed.
  This records a notification note, not a claim of legal compliance.
