# Existing Telegram contact relay implementations

Research snapshot: **29 November 2026**. This is a source comparison for the
first standalone `tg-contact-relay` implementation, not a claim that any
reference project has passed a production security audit.

The repositories were shallow-cloned for read-only inspection. Source,
storage schemas, available test files, license files and open issue listings
were inspected. Their programs and tests were **not executed**. No source code
was copied from these projects. The findings below refer to the pinned commits
so subsequent upstream changes do not silently change the evidence.

## Availability, licenses and tests

| Repository | Inspected commit | License file | Tests and issue snapshot |
| --- | --- | --- | --- |
| `apkuzmin/telegram-support-bot` | [`449898e`](https://github.com/apkuzmin/telegram-support-bot/tree/449898e60151fa8a3a9ecfc0f6118cf552756f71) | [MIT, copyright 2024 apkuzmin](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/LICENSE) | Extensive [`tests/`](https://github.com/apkuzmin/telegram-support-bot/tree/449898e60151fa8a3a9ecfc0f6118cf552756f71/tests) for topic delivery, replies, database transactions, message edits and the omnichannel API. No open issues returned by the GitHub issue API. |
| `nessshon/support-bot` | [`7e2b3d2`](https://github.com/nessshon/support-bot/tree/7e2b3d25a71e82f9ff8d151a99230030ffd71fed) | [MIT, copyright 2024 Shon Ness](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/LICENSE) | No test directory/test files found in the inspected tree. No open issues returned by the GitHub issue API. |
| `MasterGroosha/telegram-feedback-bot-topics` | [`3db1cf7`](https://github.com/MasterGroosha/telegram-feedback-bot-topics/tree/3db1cf76b7c9df9633193618cd2564cbfb3248ba) | [MIT, copyright 2024-present Aleksandr K.](https://github.com/MasterGroosha/telegram-feedback-bot-topics/blob/3db1cf76b7c9df9633193618cd2564cbfb3248ba/LICENSE) | No test files found. Open [issue #13](https://github.com/MasterGroosha/telegram-feedback-bot-topics/issues/13) reports multiple topics created on the first interaction. |
| `MasterGroosha/telegram-feedback-bot` | [`6506fcc`](https://github.com/MasterGroosha/telegram-feedback-bot/tree/6506fcc6166c584519688131c4b9e7ccf71a74c5) | [MIT, copyright 2021-now Groosha](https://github.com/MasterGroosha/telegram-feedback-bot/blob/6506fcc6166c584519688131c4b9e7ccf71a74c5/LICENSE) | No test files found. Open issues [#20](https://github.com/MasterGroosha/telegram-feedback-bot/issues/20) (proxy support) and [#6](https://github.com/MasterGroosha/telegram-feedback-bot/issues/6) (display sender name/username). |
| `dortanes/tg-support-bot` | Not available | Not verifiable | `git clone`, GitHub repository API and issue queries returned repository-not-found/HTTP 404. A repository search under the owner returned no matching public repository. Its architecture and license cannot be asserted from the supplied description. |
| `LimiNode/tg_support_bot` | [`91d426e`](https://github.com/LimiNode/tg_support_bot/tree/91d426eb6f613922c306292448f599b1b40c5a2e) | [MIT, copyright 2025 Yaroslav](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/LICENSE) | No test files found. No open issues returned by the GitHub issue API. |

An empty open-issue list is not evidence that a repository has no defects.
The unavailable `dortanes` project is explicitly left unverified rather than
replaced by a guessed repository or undocumented implementation.

## 1. apkuzmin/telegram-support-bot

This is the closest reference by technology, but its current source contains
two materially different layers: the small Telegram topic bot and a larger
omnichannel subsystem. The latter includes its own authentication, file
storage, realtime events, outbox and migration machinery. Those features should
not be attributed to the small topic bot indiscriminately.

### Routing and persistent message pairs

[`support_bot/db.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/db.py#L107)
stores user/topic conversations and message links. Link lookup scopes a source
message to its **source chat**, source message ID and target chat. This matters
because a Telegram `message_id` is not globally unique across private chats.

[`support_bot/telegram_utils.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/telegram_utils.py#L25)
builds `ReplyParameters` from that persisted pair, sets
`allow_sending_without_reply=True`, and preserves selected quote text,
entities and quote position. It returns no reply target when no pair is known.
This is preferable to extracting an arbitrary recipient from displayed text.

[`support_bot/handlers/operator.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/handlers/operator.py#L22)
looks up the user through the topic, copies the operator message and records
links in both directions inside one database transaction. It catches a user
blocking the bot (`TelegramForbiddenError`) and informs the operator.

### Topic creation and recovery

[`support_bot/topic_manager.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/topic_manager.py#L56)
uses a per-user asyncio lock around the initial topic lookup/create operation.
Its copy path recreates a topic only after an explicit `TelegramBadRequest`
matching a missing/closed thread, rather than treating every network failure
as a missing topic. The retry drops an old reply reference after the old topic
has disappeared.

The in-process lock is useful for one polling consumer; it is not a distributed
lock for several processes. The source still has a remote-create/database-save
failure window because Telegram topic creation and SQLite commit cannot form
one atomic transaction.

### Media, edits and operator authorization

The small bot uses `copy_message` for text and ordinary attachments, keeping
Telegram entities instead of rebuilding user text as HTML. Its tests exercise
photos, documents, voice, audio, video, animation and stickers. No album
aggregation logic was found in the small topic path; per-message copying
should not be described as preserving an album.

[`support_bot/message_editor.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/message_editor.py)
and edited-message handlers synchronize editable copies. Their tests cover
formatted text, media and visible failure when the edit cannot be applied.

[`support_bot/main.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/main.py#L70)
restricts operator routers to the configured group. The small bot's operator
handler does not itself require a configured operator user-ID allowlist. Our
security contract is stricter: both the group and operator ID must match.

### HTTP integration and delivery state

The larger
[`support_bot/omnichannel/storage.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/omnichannel/storage.py#L793)
claims outbox events, stores failed deliveries and supports explicit manual
retry. The
[`telegram_bridge.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/omnichannel/telegram_bridge.py)
keeps topic locks and records Telegram delivery outcomes. Its API has role and
conversation-scoped authentication through
[`auth.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/omnichannel/auth.py)
and production settings validation in
[`settings.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/support_bot/omnichannel/settings.py).

That subsystem solves a much wider helpdesk problem and stores message/file
content. Importing it would add migrations, auth tokens, event/outbox storage,
uploads and operational complexity that the current contact relay does not
need. We adopt scoped routes and explicit delivery states, not its whole
omnichannel architecture.

### Test evidence worth reproducing locally

- [`tests/test_db.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/tests/test_db.py#L9): an unrelated write must not commit another task's transaction; rollback and commit ownership are tested.
- [`tests/test_topic_manager.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/tests/test_topic_manager.py): topic recovery, formatting-safe copying and failure reporting.
- [`tests/test_operator_handler.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/tests/test_operator_handler.py): operator replies, quote metadata, media and edits.
- [`tests/test_telegram_utils.py`](https://github.com/apkuzmin/telegram-support-bot/blob/449898e60151fa8a3a9ecfc0f6118cf552756f71/tests/test_telegram_utils.py): known and missing reply pairs.

## 2. nessshon/support-bot

This reference has the strongest compact delivery logic among the inspected
topic bots. It uses Redis, so its storage backend is not adopted.

### Delivery ordering, recovery and retries

[`app/bot/chats/delivery.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/chats/delivery.py#L24)
holds a per-user lock across topic resolution, queued messages and current
delivery. Its background retry and message handler therefore cannot flush the
same queue simultaneously. Queue entries contain Telegram message IDs and are
removed chunk by chunk after successful copying. The next user message can
also flush earlier undelivered messages.

It recreates a topic only for `message thread not found` and re-reads the
stored user record under the delivery lock. A failed profile card does not
invalidate an already saved topic in
[`app/bot/chats/topic.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/chats/topic.py#L35).

[`app/bot/middlewares/retry_after.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/middlewares/retry_after.py#L13)
retries explicit Telegram flood waits only, with three attempts and a maximum
wait of 60 seconds. This is materially safer than retrying an arbitrary send
timeout, where the server may have accepted a message already. The higher
level queue still needs its own ambiguity policy; the source is not proof of
exactly-once delivery.

[`chat_order.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/middlewares/chat_order.py)
tracks update order by `(chat_id, thread_id)` so later edits or replies do not
overtake a still-running prior delivery. Its shutdown path waits for in-flight
work with a bounded deadline. Our version can use a smaller bounded queue or
serialized consumer rather than copying the full middleware system.

### Albums and reply safety

[`app/bot/chats/relay.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/chats/relay.py#L25)
uses sorted `copyMessages` batches for albums. For an album that itself is a
reply, it uses `sendMediaGroup` with file IDs and caption entities because
`copyMessages` cannot express the reply relationship. The
[`album.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/middlewares/album.py)
aggregator delays dispatch until the group is collected, keys the group with
bot/chat context and has storage/locking limits.

[`app/storage/users.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/storage/users.py#L118)
stores links by `(chat_id, message_id)` with a 30-day TTL. It refuses to invent
message pairs when a bulk copy returns fewer IDs than were requested. That is
important: Telegram can skip unsupported/deleted messages in a batch, so a
blind `zip(source_ids, result_ids)` can associate subsequent messages with the
wrong original.

### Notes, commands, privacy and spam

[`app/bot/handlers/group/message.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/handlers/group/message.py)
ignores topic/pin service messages and all unknown slash commands. A mistyped
command is not sent to a user. It catches Telegram API errors and tells an
operator when a user has blocked the bot. Its
[`group/command.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/handlers/group/command.py)
has a persistent `/silent` topic mode that separates internal discussion from
outgoing responses, plus ban/information/delete commands.

The group routers are filtered to the configured group/thread, but the
inspected path relies on access to that group, not an independent operator-ID
allowlist. We retain our stricter authorization. It also deliberately forwards
an already-forwarded user message in some cases. Our administrator-to-user
path must always copy or safely reconstruct content, never forward personal
operator metadata.

[`throttling.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/middlewares/throttling.py)
uses bounded TTL caches, counts a collected album as one message, and warns a
flooding user only once per interval. It avoids turning incoming spam into an
equally large stream of warning messages. The private-user routing also has a
CAPTCHA verification state.

[`app/texts.py`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/texts.py#L21)
validates locale keys and format placeholders at startup. Missing translations
or an invalid placeholder fail predictably before a user reaches the affected
message. [`check_group`](https://github.com/nessshon/support-bot/blob/7e2b3d25a71e82f9ff8d151a99230030ffd71fed/app/bot/chats/topic.py#L18)
checks that the configured group is a forum and that the bot can manage topics
before changing its persistent routing state.

## 3. MasterGroosha/telegram-feedback-bot-topics

The code is a useful small example of a topic bot with persistent pairs and
Fluent localization, not a concurrency/recovery template to copy unchanged.

- [`bot/db/models.py`](https://github.com/MasterGroosha/telegram-feedback-bot-topics/blob/3db1cf76b7c9df9633193618cd2564cbfb3248ba/bot/db/models.py#L11) models links with both chat IDs and both message IDs. User IDs use `BIGINT` and topic IDs use `INTEGER`.
- [`user_to_topic_manager.py`](https://github.com/MasterGroosha/telegram-feedback-bot-topics/blob/3db1cf76b7c9df9633193618cd2564cbfb3248ba/bot/middlewares/user_to_topic_manager.py) performs a lookup then remote topic creation then commit without a per-user creation lock. `UNIQUE(user_id, topic_id)` does not enforce one topic for a user. The open [issue #13](https://github.com/MasterGroosha/telegram-feedback-bot-topics/issues/13) specifically reports duplicate first-contact topics and suggests event isolation; the fix was not assumed present.
- [`group_talk.py`](https://github.com/MasterGroosha/telegram-feedback-bot-topics/blob/3db1cf76b7c9df9633193618cd2564cbfb3248ba/bot/handlers/group_talk.py) copies messages and synchronizes editable text/media. It reports failed deliveries instead of silently claiming success.
- [`filters/service_messages.py`](https://github.com/MasterGroosha/telegram-feedback-bot-topics/blob/3db1cf76b7c9df9633193618cd2564cbfb3248ba/bot/filters/service_messages.py) explicitly filters topic/pin/background service events.
- [`handlers/__init__.py`](https://github.com/MasterGroosha/telegram-feedback-bot-topics/blob/3db1cf76b7c9df9633193618cd2564cbfb3248ba/bot/handlers/__init__.py) separates private and configured-forum routers. It does not add our separate operator allowlist.
- [`config_reader.py`](https://github.com/MasterGroosha/telegram-feedback-bot-topics/blob/3db1cf76b7c9df9633193618cd2564cbfb3248ba/bot/config_reader.py) validates TOML sections with Pydantic and uses `PostgresDsn`. We keep SQLite and our instance-file contract rather than introducing its PostgreSQL/SQLAlchemy/Alembic stack.

No dedicated media-group aggregation or explicit rate-limit retry machinery was
found in the inspected forwarding path. No tests were found in this checkout.

## 4. MasterGroosha/telegram-feedback-bot

This is a useful lower bound on implementation size. It has no topic database.

[`bot/handlers/usermode.py`](https://github.com/MasterGroosha/telegram-feedback-bot/blob/6506fcc6166c584519688131c4b9e7ccf71a74c5/bot/handlers/usermode.py)
adds a `#id<user_id>` tag to user text or media captions. The
[`adminmode.py`](https://github.com/MasterGroosha/telegram-feedback-bot/blob/6506fcc6166c584519688131c4b9e7ccf71a74c5/bot/handlers/adminmode.py#L13)
handler extracts that ID from the replied-to message and sends a copy of the
administrator's reply. Unknown/missing routing produces an explicit error.
This avoids a database but ties routing to visible content and caption limits.

[`admin_no_reply.py`](https://github.com/MasterGroosha/telegram-feedback-bot/blob/6506fcc6166c584519688131c4b9e7ccf71a74c5/bot/handlers/admin_no_reply.py)
requires Reply, so writing an ordinary note without Reply cannot accidentally
choose a recipient. The admin filter is the configured chat ID rather than a
separate allowlist.

[`blocklists.py`](https://github.com/MasterGroosha/telegram-feedback-bot/blob/6506fcc6166c584519688131c4b9e7ccf71a74c5/bot/blocklists.py)
explicitly holds ban/shadowban sets in memory; restarting clears them.
[`message_edit.py`](https://github.com/MasterGroosha/telegram-feedback-bot/blob/6506fcc6166c584519688131c4b9e7ccf71a74c5/bot/handlers/message_edit.py)
warns that editing cannot update the recipient's copy. We should document an
unsupported edit rather than imply that every change is synchronized.

The project has polling and webhook launch paths in
[`bot/__main__.py`](https://github.com/MasterGroosha/telegram-feedback-bot/blob/6506fcc6166c584519688131c4b9e7ccf71a74c5/bot/__main__.py),
but no persistent topic/reply state or automated tests in the inspected tree.
We adopt the small explicit boundaries, not hashtag recipient parsing or
in-memory bans.

## 5. dortanes/tg-support-bot

The exact supplied repository URL was unavailable to the authenticated GitHub
API on the research date. It may have been renamed, removed or made private;
the reason cannot be determined from HTTP 404. Topic recovery, operator
anonymity, attachment handling and licensing therefore remain unverified for
this reference. No code or architectural claim from this unavailable source is
used as evidence.

## 6. LimiNode/tg_support_bot

The source confirms that this is a different product: an internal support
submission workflow with email authorization and categories, implemented with
`python-telegram-bot`, not our aiogram topic relay.

- [`modules/config.py`](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/modules/config.py) loads YAML UI/auth settings.
- [`modules/template_engine.py`](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/modules/template_engine.py) uses Jinja2 with autoescaping and defined failure handling. Separating text from behavior is useful; adding Jinja2 for a small fixed set of relay messages is not necessary.
- [`modules/admin_commands.py`](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/modules/admin_commands.py) checks `is_admin` before altering email permissions. [`auth_utils.py`](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/modules/auth_utils.py) combines root admin and database permissions.
- [`modules/storage.py`](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/modules/storage.py) has persistent users, allowed emails and admins but no Forum Topic/message-copy route table.
- [`modules/flow.py`](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/modules/flow.py) enforces submission length/rate limits, sends summaries to a support chat/email and downloads files for email attachment delivery. Its request counters live in `context.user_data`, and media buffering in [`media_group_buffer.py`](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/modules/media_group_buffer.py) is in memory.
- [`pyproject.toml`](https://github.com/LimiNode/tg_support_bot/blob/91d426eb6f613922c306292448f599b1b40c5a2e/pyproject.toml) exposes a CLI entry point and pins dependencies. This packaging pattern is useful without importing its workflow or Telegram framework.

Keep YAML configuration, external messages, explicit admin checks and a CLI.
Do not move employee email authorization, categories/FSM, SMTP delivery, file
downloads or stored message content into this relay. The existing code is not
a replacement for persistent two-way topic routing.

## Comparison and decisions for this project

The following defects were identified in the **migration input** under
`src/tg_contact_relay`, rather than inferred from a README. They are acceptance
checks for the standalone implementation; this list is not an assertion that
an unchanged prototype is production-ready.

| Area | Migration-input finding | Decision / acceptance check |
| --- | --- | --- |
| Reply routes | `storage.py:route_for_user_message` looked up a bare message ID across all private chats. | Scope every source message by its chat/user and destination, test two users with identical message IDs. Never pick the newest global row. |
| Instance isolation | An instance could be pointed at another instance's existing SQLite database without an identity check. | Separate paths plus a persistent binding to the configured bot/admin group; reject conflicting identity rather than reinterpret routes. |
| Polling ownership | Starting two service processes could create two polling consumers for a token and duplicate topics. | One process per instance, explicit startup validation/lock and documented one-token ownership. Do not rely on a Python lock to coordinate processes. |
| Topic recovery | `_ensure_dialog` caught every Telegram API exception when reopening and could create a replacement after a timeout or 429. | Recreate only on explicit missing-thread responses; respect bounded `retry_after`; leave ambiguous outcomes visible instead of blind retries. |
| Topic notices | A failure sending the profile card could make a successfully created/saved topic appear failed. | Persist the route first; treat a profile/system notice as best effort, separately from message delivery. |
| Admin privacy and notes | Unknown slash commands and ordinary internal notes could reach a user. | Ignore unknown commands and service events. Provide an explicit local-note convention (for example `/note`) or a persistent silent mode. Never forward the administrator's account metadata. |
| Operator errors | The outgoing administrator handler lacked visible blocked-bot/failure reporting. | Distinguish definite rejection, explicit flood wait and ambiguous transport failure; notify the operator without leaking raw tokens/user content. |
| Albums | Messages were copied separately, losing album grouping. | Aggregate a bounded number of items for a bounded time; preserve order. If bulk copy skips an item, do not invent message pairs. Do not download media. |
| Delivery state | Update dedup was committed after a handler that could partly send and then fail. | Persist definite outcomes; do not retry an uncertain send automatically. Explain the crash window and exactly-once limitation. |
| Shutdown and load | Per-user creation locks and pending updates had no meaningful global admission bound. | Bound in-flight work/album buffers; drain or cancel within a defined deadline. One user's failure must not stop HTTP or other dialogs. |
| Localization | Only four keys were external and missing files produced raw key names. | Externalize all user/operator messages, validate required keys/placeholders before running. Resolve relative locale paths from the instance config directory. |
| Config correctness | Missing config/empty environment values could silently select defaults, including an empty database path; string booleans could be truthy. | Validate types, required fields, unknown keys and effective paths. Empty template secrets stay missing; blank optional overrides do not erase valid YAML values. |
| Telegram-only mode | CLI always launched HTTP even when the contact endpoint was disabled. | A Telegram-only instance must not bind an HTTP socket. Keep one shared lifecycle implementation. |
| Web protection | Small field limits do not bound an incoming JSON body's total size; CORS is not authentication or anti-spam. | Bound request bytes, validate CAPTCHA/action/hostname and reserve rolling rate capacity atomically. Preserve the existing web-form contract. |

### First-version priorities

Ship the independent package, validated instance configuration/localization,
SQLite routes and isolation, bounded polling/media handling, basic commands,
safe delivery failures and the existing web form API. Test with mocked APIs,
including two users with colliding message IDs, duplicate updates, topic
creation races, deleted/closed topics, unauthorized operators and shutdown.

Keep employee authorization, SMTP forwarding, dashboards, CRM/ticket systems,
AI assistants, campaigns, multi-tenant database servers and full message
archives out of this version. Reactions, deletions and comprehensive edit
synchronization are suitable roadmap items if users need them; their current
limitations must be stated in the documentation. Avoid adding Redis,
PostgreSQL or another framework just because a reference uses it.

### Licensing boundary

MIT references permit reuse with their copyright/license notices preserved.
This research adopts ideas, not source text. If code is imported later, record
the exact source commit and attribution rather than representing imported code
as original. No reuse is authorized from the unavailable `dortanes` source.
The existing earlier reference `kubmakk/AnonBot` had no reported repository
license in the prior review and is not a source to copy. The public project
keeps its own MIT license and separate instance configurations remain outside
the reusable package.
