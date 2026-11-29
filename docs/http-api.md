# HTTP API

`GET /healthz` returns `{"status":"ok"}` without configuration details.
When Telegram polling is enabled but has stopped or crashed, it returns HTTP
`503` with `{"status":"degraded", "polling": ...}` so an external health
check can restart the instance.

When `features.web_contact_api` is enabled, `POST /api/v1/contact` accepts
`subject`, optional `name`, `email`, `message`, `captcha_token` and the empty
honeypot `website`. It returns `202` after Telegram accepts the message, `400`
or `422` for invalid input/CAPTCHA, `429` for limits, `502` when Telegram
definitively rejects the message and `503` when the transport result is
uncertain. A `503` uncertain result is deliberately not an invitation to
retry automatically because Telegram may already have accepted the message.
CORS is restricted by `ALLOWED_ORIGINS`.
