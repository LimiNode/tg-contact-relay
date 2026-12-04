"""Small, explicit operator workflow for unresolved Telegram deliveries."""
from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from collections.abc import Sequence
from pathlib import Path

from .process_lock import ProcessLock
from .storage import ConversationStore
from . import __version__


def _records(store: ConversationStore, state: str | None) -> int:
    records = store.delivery_records(state=state)
    if not records:
        print("No delivery records.")
        return 0
    print("source_chat\tsource_message\ttarget_chat\tstate")
    for source_chat, source_message, target_chat, delivery_state in records:
        print(f"{source_chat}\t{source_message}\t{target_chat}\t{delivery_state}")
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Inspect and explicitly resolve uncertain tg-contact-relay deliveries"
    )
    parser.add_argument("--database", required=True, help="Path to the instance SQLite database")
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="List delivery claims")
    list_parser.add_argument("--state", choices=sorted(ConversationStore.DELIVERY_STATES))

    email_list = subparsers.add_parser("email-list", help="Inspect email delivery metadata without reading mail")
    email_list.add_argument("--state", choices=("pending", "delivered", "retry", "uncertain", "skipped"), default="uncertain")
    email_list.add_argument("--limit", type=int, default=100)

    purge = subparsers.add_parser("purge-routes", help="Remove Reply mappings of a closed conversation")
    purge.add_argument("--user-id", type=int, required=True)

    resolve = subparsers.add_parser("resolve", help="Confirm delivery without restoring Reply context, or request a new submission")
    resolve.add_argument("--source-chat", required=True, type=int)
    resolve.add_argument("--source-message", required=True, type=int)
    resolve.add_argument("--target-chat", required=True, type=int)
    resolve.add_argument("--action", choices=("mark-delivered", "retry"), required=True)
    args = parser.parse_args(argv)
    if not Path(args.database).is_file():
        parser.error("Instance database does not exist")

    if args.command == "email-list":
        if not 1 <= args.limit <= 500:
            parser.error("--limit must be between 1 and 500")
        uri = Path(args.database).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'email_deliveries'").fetchone() is None:
                print("No email delivery metadata.")
                return
            rows = conn.execute(
                "SELECT mailbox, folder, uidvalidity, uid, state, updated_at FROM email_deliveries WHERE state = ? ORDER BY updated_at, uid LIMIT ?",
                (args.state, args.limit),
            ).fetchall()
        print("mailbox\tfolder\tuidvalidity\tuid\tstate\tupdated_at")
        for row in rows:
            print("\t".join(str(value) for value in row))
        return

    if args.command == "purge-routes":
        try:
            with ProcessLock(args.database):
                removed = ConversationStore(args.database).purge_closed_routes(args.user_id)
        except (ValueError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from None
        print(f"Removed {removed} Reply routes. Delivery claims and active rate limits are retained.")
        return

    if args.command == "list":
        _records(ConversationStore(args.database), args.state)
        return
    try:
        # Reconciliation must not race a delivery in the running service.
        with ProcessLock(args.database):
            store = ConversationStore(args.database)
            if args.action == "mark-delivered":
                changed = store.delivery_state(args.source_chat, args.source_message, args.target_chat, "verified_delivered_no_route")
            else:
                changed = store.retry_delivery(args.source_chat, args.source_message, args.target_chat)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
    if not changed:
        raise SystemExit("No sending/uncertain claim found.")
    if args.action == "mark-delivered":
        print("Delivery verified without a restored Reply route (verified_delivered_no_route). No automatic replay will be attempted.")
    else:
        print("Claim recorded as released. Ask the sender to submit a new message; the original will not be replayed.")


if __name__ == "__main__":
    main()
