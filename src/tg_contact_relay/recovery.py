"""Small, explicit operator workflow for unresolved Telegram deliveries."""
from __future__ import annotations

import argparse
from collections.abc import Sequence

from .storage import ConversationStore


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
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="List delivery claims")
    list_parser.add_argument("--state", choices=("sending", "uncertain", "delivered"))

    resolve = subparsers.add_parser("resolve", help="Mark a claim delivered or release it for a supervised retry")
    resolve.add_argument("--source-chat", required=True, type=int)
    resolve.add_argument("--source-message", required=True, type=int)
    resolve.add_argument("--target-chat", required=True, type=int)
    resolve.add_argument("--action", choices=("mark-delivered", "retry"), required=True)
    args = parser.parse_args(argv)
    store = ConversationStore(args.database)

    if args.command == "list":
        _records(store, args.state)
        return
    if args.action == "mark-delivered":
        changed = store.delivery_state(args.source_chat, args.source_message, args.target_chat, "delivered")
        if not changed:
            raise SystemExit("No unresolved claim found, or the claim is already delivered.")
        print("Delivery marked delivered. No automatic replay will be attempted.")
        return
    changed = store.retry_delivery(args.source_chat, args.source_message, args.target_chat)
    if not changed:
        raise SystemExit("No sending/uncertain claim found.")
    print("Delivery claim released. Verify Telegram first, then ask the sender to submit the message again.")


if __name__ == "__main__":
    main()
