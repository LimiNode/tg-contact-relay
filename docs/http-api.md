# HTTP API

`GET /healthz` returns `{"status":"ok"}` without configuration details.
Readiness also requires a fresh completed poll for each enabled channel and checks
worker progress age and SQLite. Startup validation alone is not readiness, and
auxiliary acknowledgement edits/deletions cannot restore it. A `stale` component means
its expected progress budget was exceeded. Local `GET /livez` distinguishes a
stalled/local failure from a retrying remote dependency: retries can be live
while not ready. Keep `/livez` on loopback; the public Nginx route allowlist
should expose only the existing minimal `/healthz` response.
When Telegram polling is enabled but has stopped or crashed, it returns HTTP
`503` with `{"status":"degraded", "polling": ...}` during shutdown. The
supported CLI also stops Uvicorn gracefully and exits nonzero; this process
exit, rather than the health-check response, triggers systemd's
`Restart=on-failure`. Invalid initial Telegram configuration aborts startup;
temporary network/server failures retry while reporting degraded readiness.

When inbound email is enabled, health also includes `"email":"ok"` after
the first successful mailbox check. Before that check, while reconnecting,
or after an unexpected worker stop, it returns `503` with an `email` state
of `starting`, `degraded`, `failed` or `stopped`. These are fixed status names;
the response contains no mailbox address, password or mail contents. A
temporary IMAP failure keeps the worker running for reconnect attempts. An
unexpected worker exit asks the supported CLI to stop HTTP and exit nonzero.
Telegram/email-only instances open no HTTP listener.

When `features.web_contact_api` is enabled, `POST /api/v1/contact` accepts
`subject`, optional `name`, `reply_contact`, `message`, `captcha_token` and the empty
honeypot `website`. Supply a non-empty single line of up to 512 characters in
`reply_contact`, for example `Telegram: @username`, a profile link, a phone
number or an email address. Control characters and line separators are rejected.
Existing clients can continue sending `email` instead. When both fields are
supplied, both must pass validation and the notification uses `reply_contact`.

The API returns `202` after Telegram accepts the message, `400`
or `422` for invalid input/CAPTCHA, `429` for limits, `502` when Telegram
definitively rejects the message and `503` when the transport result is
uncertain. A `503` uncertain result is deliberately not an invitation to
retry automatically because Telegram may already have accepted the message.
CORS is restricted by `ALLOWED_ORIGINS`.

With `privacy.require_consent: true`, requests must also include the strict
boolean `consent: true` and a `consent_version` matching the configured ASCII
identifier. This applies equally to legacy `email` clients. Missing, stale or
non-boolean consent is rejected with `422`. A localized consent/version note
is appended to the Telegram notification; no separate consent database is
created. The instance owner maintains the corresponding document versions.

Messages exceeding Telegram's UTF-16 limit are split into escaped chunks.
If only part is confirmed, the API reports an uncertain outcome, retaining
the reservation instead of encouraging an automatic resend.

There is no durable HTTP outbox or per-inquiry reconciliation journal in
this beta. Retained rate-limit reservations are accounting only, not a record
that an individual message was delivered. The recovery CLI covers Telegram
relay claims, not web submissions. Users should check with the operator via
the contact bot before resubmitting an uncertain web inquiry.
