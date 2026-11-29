# Architecture

Each instance runs one process with one aiogram polling consumer and one SQLite
database. FastAPI and aiogram share an asyncio event loop. Set
`features.web_contact_api: false` for a Telegram-only instance.

SQLite stores only routing metadata: user-to-topic dialogs, copied-message
routes, processed update IDs, rate-limit timestamps and delivery claims.
Message bodies and media are never stored. Per-user locks plus SQLite
uniqueness prevent duplicate topics during concurrent first messages. Delivery
claims use `sending -> delivered|uncertain`; an uncertain claim is resolved
only through the explicit recovery CLI, never by an automatic replay.

Website inquiries have no Telegram user ID. They go to the configured website
topic and are never guessed into a private conversation. `copyMessage`, rather
than `forwardMessage`, keeps operator identity private.
