# Operator recovery

## Email inspection and closed-dialog cleanup

`tg-contact-relay-recover --database /path/relay.sqlite3 email-list --state uncertain --limit 100`
opens SQLite read-only and lists only mailbox digest, folder, UIDVALIDITY, UID,
state and timestamp. It neither reads message bodies nor retries delivery.
After a UIDVALIDITY change, manually compare new mailbox messages against the
Email topic. The new baseline can skip messages; do not bulk-import old mail
or reset deduplication claims to work around it.

After closing a dialog and stopping the service, use
`tg-contact-relay-recover --database /path/relay.sqlite3 purge-routes --user-id ID`.
It removes only obsolete Reply mappings. Delivery claims, polling offsets and
active rate counters are retained to prevent replay and limit bypass. Delete
the unneeded conversation separately in Telegram; the CLI does not delete it.

## Telegram delivery states

This CLI covers Telegram relay deliveries only. It stores identifiers and
states, not message bodies or media. Exactly-once delivery cannot be
guaranteed after an arbitrary Telegram/network failure.

| State | Meaning | Allowed next states |
| --- | --- | --- |
| `sending` | A claim was saved before a copy request; a crash can leave its result unknown. | `delivered`, `uncertain`, `verified_delivered_no_route`, `released` |
| `delivered` | Telegram confirmed the copy and a Reply route is saved. | Terminal |
| `uncertain` | Transport or partial-copy result cannot safely establish delivery. | `verified_delivered_no_route`, `released` |
| `verified_delivered_no_route` | Operator checked Telegram and confirmed receipt; the CLI does not restore the copied message ID or Reply mapping. | Terminal |
| `released` | Operator chose to request a new submission after checking Telegram. The original claim is retained. | Terminal |

No state automatically retries a copy. All saved claims, including `released`,
suppress replay of the original source message. A new submission has a new
message ID and uses the ordinary relay path. The CLI never advances or rewinds
polling offsets, and does not invent destination IDs.

A route proves delivery only when its explicit `source_chat_id`,
`source_message_id` and `target_chat_id` all match the claim. The source
message must also match the private/admin message pair and its direction.
A matching message ID in another chat, target or dialog is not evidence.

Schema version 1 migrates routes and delivery states in one transaction.
Historical routes without explicit chat scope remain usable as legacy Reply
lookups, but cannot prove the exact delivery identity. Their old `delivered`
claims become `verified_delivered_no_route`; no route, claim or update ID is
deleted. Existing fully scoped proofs preserve `delivered`. Migration failure
rolls back table renames, column additions, copied data and the schema version,
so opening the database again safely retries the upgrade.

## Inspect and reconcile

Inspect claims locally; the output contains Telegram identifiers and should
not be published. Use the exact instance database path.

```sh
tg-contact-relay-recover --database /var/lib/tg-contact-relay/liminode/relay.db list --state uncertain
tg-contact-relay-recover --database /var/lib/tg-contact-relay/liminode/relay.db list --state sending
```

Before resolving records, stop the instance and back up its SQLite file.
Mutations acquire the same process lock as the running service and refuse to
run while it owns the database.

```sh
sudo systemctl stop tg-contact-relay@liminode
```

Compare the source chat/message and destination conversation with Telegram.
For a partial album, inspect every item separately. The returned subset from
`copyMessages` does not identify which source items were skipped, so the relay
does not infer message pairs.

If the message arrived, explicitly confirm receipt:

```sh
tg-contact-relay-recover --database /var/lib/tg-contact-relay/liminode/relay.db resolve --source-chat 123 --source-message 456 --target-chat -100789 --action mark-delivered
```

This records `verified_delivered_no_route`, not `delivered`. The CLI does not
restore Reply context. The user-to-topic dialog is preserved, so subsequent
messages still reach that user; a reply without a saved message pair is sent
without quoting the original message. Existing valid mappings are not deleted.

If it did not arrive, record the decision to request a **new** message:

```sh
tg-contact-relay-recover --database /var/lib/tg-contact-relay/liminode/relay.db resolve --source-chat 123 --source-message 456 --target-chat -100789 --action retry
sudo systemctl start tg-contact-relay@liminode
```

The `retry` action records `released`; it neither deletes the original claim
nor sends anything. Ask the sender to submit the message again after restart.
If receipt cannot be determined, leave `sending`/`uncertain` unresolved rather
than treating the message as definitely absent.

## HTTP limitation

Web-form submissions do not have an operator reconciliation journal in this
beta. An uncertain HTTP result may mean Telegram accepted the inquiry. Its
retained rate-limit reservation is not a delivery record, and this CLI cannot
recover it. Check the Website topic manually and contact the operator through
the bot before resubmitting. A durable HTTP outbox remains future work.
