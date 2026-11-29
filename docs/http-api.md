# HTTP API

`GET /healthz` returns `{"status":"ok"}` without configuration details.

When `features.web_contact_api` is enabled, `POST /api/v1/contact` accepts
`subject`, optional `name`, `email`, `message`, `captcha_token` and the empty
honeypot `website`. It returns `202` after Telegram accepts the message, `400`
or `422` for invalid input/CAPTCHA, `429` for limits and `503` for delivery
failure. CORS is restricted by `ALLOWED_ORIGINS`.
