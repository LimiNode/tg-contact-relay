# Two-way relay research

Reviewed 29 November 2026 before extending Contact Relay. The repositories
below were used as architectural references only; no source files were copied.

| Repository | License | Useful pattern | Decision |
| --- | --- | --- | --- |
| [nessshon/support-bot](https://github.com/nessshon/support-bot) | MIT | Forum Topic per user, `copy_message`, admin commands, persistent user state | Use the topic/message-route model; keep this service smaller and SQLite-only |
| [17sho/telegram-support-relay-bot](https://github.com/17sho/telegram-support-relay-bot) | MIT | Separate polling server, reply routing and media copying | Keep polling in the same FastAPI process, with one dispatcher and lifecycle shutdown |
| [bralbral/telegram-feedback-bot](https://github.com/bralbral/telegram-feedback-bot) | Apache-2.0 | Admin chat filters and content-type handling | Require both configured admin chat ID and admin user ID; do not copy its deployment stack |
| [kubmakk/AnonBot](https://github.com/kubmakk/AnonBot) | No repository license reported | Minimal `copy_to` reply mapping | Treat in-memory mapping as a prototype only; persist routes in SQLite |

The implementation uses `copyMessage` rather than `forwardMessage`, so a
personal administrator account is never exposed through forwarded-message
metadata. Telegram Forum Topics are created once per private user and mapped
by user ID and thread ID. Each copied message gets a route record in SQLite so
replies can preserve the conversation context in both directions.

The site-form topic is separate from user conversations. It has no Telegram
user ID, so messages written by an administrator in that topic are deliberately
not routed anywhere; the form continues to use the submitted email for replies.
System notifications are similarly isolated. Commands and arbitrary messages
from non-authorized chats or users are ignored rather than guessed into a
conversation.

Media groups are copied item by item with `copyMessage`. This preserves the
original media and captions without downloading files; Telegram may display
the copied items as separate messages instead of one album. No polling or bot
deployment is performed by this repository change.
