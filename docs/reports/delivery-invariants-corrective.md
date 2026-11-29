# Delivery invariants corrective qualification

Reviewed baseline: `bbd62838b5c9d99e3f0f7ba87485e2b36cc7a6d6`.
The final candidate SHA and hosted CI links are recorded in PR #1's description.
This pass changes delivery identity, SQLite migration and their tests only.

## Proven invariants

1. A transition to `delivered` requires a saved route whose explicit
   `(source_chat_id, source_message_id, target_chat_id)` equals the claim's
   primary key. The shared predicate also verifies the source message against
   its private/admin message pair and checks the direction of the chat IDs.
   New relay copies save this identity from the actual copy request.
2. A foreign source chat, destination chat, source message, unrelated user or
   unscoped legacy mapping does not prove delivery. Matching local message IDs
   across chats are insufficient. Both inbound and outbound paths are tested.
3. Migration uses `PRAGMA user_version`, not SQL text substring matching, to
   upgrade the earlier schemas. Route columns, delivery table replacement,
   classification and schema version are committed in one transaction.
4. Fully scoped valid proofs keep `delivered`. Historical mappings without
   source/destination scope cannot be proven retrospectively, so their claims
   become `verified_delivered_no_route`. Dialogs, Reply pairs, update IDs and
   other claim states are not deleted. This conservative classification is
   intentional and does not invent a missing chat identity.
5. Fault injection at table rename, delivery-copy insert, old-table drop and
   classification update restores the exact original schema, route data,
   delivery data and schema version. A subsequent open successfully migrates;
   reopening an upgraded database is idempotent.
6. `released` and manually verified claims remain terminal and suppress old
   update replay. Recovery still acquires the process lock and sends nothing;
   the sender must create a new message after a `retry` decision.

## Changed implementation and tests

- `src/tg_contact_relay/storage.py`: explicit route scope, input consistency,
  one shared exact-proof predicate and atomic versioned migration.
- `src/tg_contact_relay/relay.py`: persist the actual copy request identity.
- `tests/test_recovery.py`: negative identity cases, old-state/new-state
  schema upgrade, fault rollback, replay suppression and reopening.
- Recovery, deployment and candidate-release documentation reflect the
  conservative treatment of legacy mappings.

## Limits

No HTTP outbox, public HTTP API change, release, tag, merge or deployment is
included. This qualification uses local SQLite and fake Telegram transports;
real Telegram/VPS smoke testing remains an operational check.
