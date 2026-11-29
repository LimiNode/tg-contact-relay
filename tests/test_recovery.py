from __future__ import annotations

import sqlite3
import pytest

from tg_contact_relay.process_lock import ProcessLock
from tg_contact_relay.recovery import main
from tg_contact_relay.storage import ConversationStore


def test_recovery_cli_lists_and_releases_uncertain_claim(tmp_path, capsys):
    path = tmp_path / "relay.sqlite3"
    store = ConversationStore(path)
    assert store.claim_delivery(9, 10, -1001)
    assert store.delivery_state(9, 10, -1001, "uncertain")

    main(["--database", str(path), "list", "--state", "uncertain"])
    assert "9\t10\t-1001\tuncertain" in capsys.readouterr().out

    main([
        "--database", str(path), "resolve",
        "--source-chat", "9", "--source-message", "10", "--target-chat", "-1001",
        "--action", "retry",
    ])
    assert store.delivery_records() == [(9, 10, -1001, "released")]
    assert not store.claim_delivery(9, 10, -1001)
    assert store.claim_delivery(9, 11, -1001)


def test_recovery_cli_marks_delivery_only_by_explicit_action(tmp_path, capsys):
    path = tmp_path / "relay.sqlite3"
    store = ConversationStore(path)
    assert store.claim_delivery(9, 10, -1001)
    assert store.delivery_state(9, 10, -1001, "uncertain")
    main([
        "--database", str(path), "resolve",
        "--source-chat", "9", "--source-message", "10", "--target-chat", "-1001",
        "--action", "mark-delivered",
    ])
    assert store.delivery_records(state="verified_delivered_no_route") == [(9, 10, -1001, "verified_delivered_no_route")]
    assert store.delivery_records(state="delivered") == []
    assert store.route_for_user_message(9, 10) is None
    assert not store.claim_delivery(9, 10, -1001)
    assert "without a restored Reply route" in capsys.readouterr().out


def test_delivered_requires_route_and_remains_terminal(tmp_path):
    store = ConversationStore(tmp_path / "relay.sqlite3")
    store.claim_delivery(9, 10, -1001)
    with pytest.raises(ValueError, match="requires a saved Reply route"):
        store.delivery_state(9, 10, -1001, "delivered")
    store.add_route(admin_message_id=100, user_message_id=10, user_id=9, thread_id=701)
    assert store.delivery_state(9, 10, -1001, "delivered")
    with pytest.raises(ValueError, match="invalid delivery transition"):
        store.retry_delivery(9, 10, -1001)


def test_legacy_database_migration_preserves_claims_and_classifies_missing_routes(tmp_path):
    path = tmp_path / "relay.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.executescript("""CREATE TABLE relay_deliveries (
            source_chat_id INTEGER NOT NULL, source_message_id INTEGER NOT NULL,
            target_chat_id INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('sending', 'delivered', 'uncertain')),
            PRIMARY KEY(source_chat_id, source_message_id, target_chat_id));
            INSERT INTO relay_deliveries VALUES (9, 10, -1001, 'delivered'), (9, 11, -1001, 'sending'),
                (9, 12, -1001, 'uncertain'), (9, 13, -1001, 'delivered'),
                (-1001, 14, 9, 'delivered'), (9, 15, -1001, 'delivered');
            CREATE TABLE relay_message_routes (
                admin_message_id INTEGER PRIMARY KEY, user_message_id INTEGER,
                user_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, created_at REAL NOT NULL);
            INSERT INTO relay_message_routes VALUES (1000, 13, 9, 701, 0),
                (14, 99, 9, 701, 0), (1001, 15, 10, 702, 0);""")
    store = ConversationStore(path)
    assert store.delivery_records() == [
        (-1001, 14, 9, "delivered"), (9, 10, -1001, "verified_delivered_no_route"),
        (9, 11, -1001, "sending"), (9, 12, -1001, "uncertain"),
        (9, 13, -1001, "delivered"), (9, 15, -1001, "verified_delivered_no_route"),
    ]
    assert store.delivery_state(9, 12, -1001, "verified_delivered_no_route")
    assert ConversationStore(path).delivery_records() == store.delivery_records()


def test_recovery_refuses_to_mutate_a_running_instance(tmp_path):
    path = tmp_path / "relay.sqlite3"
    store = ConversationStore(path)
    store.claim_delivery(9, 10, -1001)
    with ProcessLock(path), pytest.raises(SystemExit, match="Another relay process"):
        main(["--database", str(path), "resolve", "--source-chat", "9", "--source-message", "10", "--target-chat", "-1001", "--action", "retry"])
    assert store.delivery_records() == [(9, 10, -1001, "sending")]
