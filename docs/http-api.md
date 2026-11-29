# HTTP API

`GET /healthz` returns `{"status":"ok"}` without configuration details.
When Telegram polling is enabled but has stopped or crashed, it returns HTTP
`503` with `{"status":"degraded", "polling": ...}` during shutdown. The
supported CLI also stops Uvicorn gracefully and exits nonzero; this process
exit, rather than the health-check response, triggers systemd's
`Restart=on-failure`. An initial Telegram validation failure aborts startup.

When `features.web_contact_api` is enabled, `POST /api/v1/contact` accepts
`subject`, optional `name`, `email`, `message`, `captcha_token` and the empty
honeypot `website`. It returns `202` after Telegram accepts the message, `400`
or `422` for invalid input/CAPTCHA, `429` for limits, `502` when Telegram
definitively rejects the message and `503` when the transport result is
uncertain. A `503` uncertain result is deliberately not an invitation to
retry automatically because Telegram may already have accepted the message.
CORS is restricted by `ALLOWED_ORIGINS`.

There is no durable HTTP outbox or per-inquiry reconciliation journal in
this beta. Retained rate-limit reservations are accounting only, not a record
that an individual message was delivered. The recovery CLI covers Telegram
relay claims, not web submissions. Users should check with the operator via
the contact bot before resubmitting an uncertain web inquiry.
