# Architecture

Each instance runs one process with one aiogram polling consumer and one SQLite
database. FastAPI and aiogram share an asyncio event loop. Set
`features.web_contact_api: false` for a Telegram-only instance.

SQLite stores only routing metadata: user-to-topic dialogs, copied-message
routes, processed update IDs, rate-limit timestamps and delivery claims.
Message bodies and media are never stored. Per-user locks plus SQLite
uniqueness prevent duplicate topics during concurrent first messages. Delivery
claims use `sending -> delivered|uncertain`; `delivered` requires a saved
Reply route. Manual confirmation uses `verified_delivered_no_route`, and a
request for a new submission uses `released`. Both are terminal and retain
the original claim. An uncertain claim is resolved only through the explicit
recovery CLI, never by an automatic replay. See [the state contract](recovery.md).

The CLI owns Uvicorn and connects fatal polling completion to graceful server
shutdown followed by exit code 1. Startup validation exceptions propagate.
This allows the supplied systemd unit to restart the process. Custom ASGI
hosts must provide equivalent supervision through `on_polling_failure`;
health-check responses alone do not restart a process.

Website inquiries have no Telegram user ID. They go to the configured website
topic and are never guessed into a private conversation. `copyMessage`, rather
than `forwardMessage`, keeps operator identity private.

HTTP delivery currently has no durable outbox or per-request reconciliation
journal. A rate-limit reservation only counts an attempt and cannot be used
to determine whether a particular inquiry arrived.

Contact notification copy is instance configuration. Each locale file defines
`contact_title`, `contact_subject`, `contact_name`, `contact_email`,
`contact_message`, `contact_locale` and one `contact_subject_*` label for every
allowed form subject. The API chooses the configured language from the first
matching `Accept-Language` range and passes only the short code (`ru`, `en`)
to Telegram; it never prints the raw browser header.
