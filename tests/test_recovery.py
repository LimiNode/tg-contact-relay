from __future__ import annotations

import sqlite3
from contextlib import contextmanager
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
    store.add_route(admin_message_id=100, user_message_id=10, user_id=9, thread_id=701, source_message_id=10, source_chat_id=9, target_chat_id=-1001)
    assert store.delivery_state(9, 10, -1001, "delivered")
    with pytest.raises(ValueError, match="invalid delivery transition"):
        store.retry_delivery(9, 10, -1001)


@pytest.mark.parametrize("route", [
    dict(source_message_id=10, source_chat_id=9, target_chat_id=-1002, user_id=9, user_message_id=10),
    dict(source_message_id=10, source_chat_id=8, target_chat_id=-1001, user_id=8, user_message_id=10),
    dict(source_message_id=11, source_chat_id=9, target_chat_id=-1001, user_id=9, user_message_id=11),
])
def test_foreign_or_colliding_route_cannot_prove_delivery(tmp_path, route):
    store = ConversationStore(tmp_path / "relay.sqlite3")
    store.claim_delivery(9, 10, -1001)
    store.add_route(admin_message_id=100, thread_id=701, **route)
    with pytest.raises(ValueError, match="requires a saved Reply route"):
        store.delivery_state(9, 10, -1001, "delivered")


def test_legacy_reply_mapping_without_chat_scope_cannot_prove_delivery(tmp_path):
    store = ConversationStore(tmp_path / "relay.sqlite3")
    store.claim_delivery(9, 10, -1001)
    store.add_route(admin_message_id=100, user_message_id=10, user_id=9, thread_id=701)
    with pytest.raises(ValueError, match="requires a saved Reply route"):
        store.delivery_state(9, 10, -1001, "delivered")


def test_outbound_route_is_scoped_to_admin_chat_and_user(tmp_path):
    store = ConversationStore(tmp_path / "relay.sqlite3")
    store.claim_delivery(-1001, 10, 9)
    store.add_route(admin_message_id=10, user_message_id=20, user_id=9, thread_id=701,
                    source_message_id=10, source_chat_id=-1002, target_chat_id=9)
    with pytest.raises(ValueError, match="requires a saved Reply route"):
        store.delivery_state(-1001, 10, 9, "delivered")
    store.add_route(admin_message_id=10, user_message_id=20, user_id=9, thread_id=701,
                    source_message_id=10, source_chat_id=-1001, target_chat_id=9)
    assert store.delivery_state(-1001, 10, 9, "delivered")


def test_scoped_route_rejects_inconsistent_message_pair(tmp_path):
    store = ConversationStore(tmp_path / "relay.sqlite3")
    with pytest.raises(ValueError, match="does not match"):
        store.add_route(admin_message_id=100, user_message_id=11, user_id=9, thread_id=701,
                        source_message_id=10, source_chat_id=9, target_chat_id=-1001)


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
        (-1001, 14, 9, "verified_delivered_no_route"), (9, 10, -1001, "verified_delivered_no_route"),
        (9, 11, -1001, "sending"), (9, 12, -1001, "uncertain"),
        (9, 13, -1001, "verified_delivered_no_route"), (9, 15, -1001, "verified_delivered_no_route"),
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


def make_scoped_legacy_database(path, *, extended_states=False):
    states = "'sending', 'delivered', 'uncertain'"
    if extended_states:
        states += ", 'verified_delivered_no_route', 'released'"
    with sqlite3.connect(path) as conn:
        conn.executescript(f"""CREATE TABLE relay_deliveries (
            source_chat_id INTEGER NOT NULL, source_message_id INTEGER NOT NULL,
            target_chat_id INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ({states})),
            PRIMARY KEY(source_chat_id, source_message_id, target_chat_id));
            INSERT INTO relay_deliveries VALUES (9, 10, -1001, 'delivered'), (9, 11, -1001, 'sending'),
                (9, 12, -1001, 'uncertain'), (-1001, 20, 9, 'delivered'),
                (9, 13, -1001, 'delivered'), (9, 14, -1001, 'delivered');
            CREATE TABLE relay_message_routes (
                admin_message_id INTEGER PRIMARY KEY, user_message_id INTEGER,
                user_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, created_at REAL NOT NULL,
                source_chat_id INTEGER, source_message_id INTEGER, target_chat_id INTEGER);
            INSERT INTO relay_message_routes VALUES (100, 10, 9, 701, 0, 9, 10, -1001),
                (20, 200, 9, 701, 0, -1001, 20, 9),
                (101, 13, 9, 701, 0, 9, 13, -1002),
                (102, 14, 10, 702, 0, 10, 14, -1001);""")
        if extended_states:
            conn.execute("INSERT INTO relay_deliveries VALUES (9, 15, -1001, 'released')")
            conn.execute("INSERT INTO relay_deliveries VALUES (9, 16, -1001, 'verified_delivered_no_route')")


@pytest.mark.parametrize("extended_states", [False, True])
def test_migration_keeps_only_exact_proofs_and_preserves_terminal_states(tmp_path, extended_states):
    path = tmp_path / "relay.sqlite3"
    make_scoped_legacy_database(path, extended_states=extended_states)
    store = ConversationStore(path)
    assert store.delivery_records(state="delivered") == [(-1001, 20, 9, "delivered"), (9, 10, -1001, "delivered")]
    assert store.delivery_records(state="verified_delivered_no_route")[:2] == [
        (9, 13, -1001, "verified_delivered_no_route"), (9, 14, -1001, "verified_delivered_no_route"),
    ]
    before = store.delivery_records()
    assert ConversationStore(path).delivery_records() == before
    if extended_states:
        assert store.delivery_records(state="released") == [(9, 15, -1001, "released")]
        assert not store.claim_delivery(9, 15, -1001)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM relay_message_routes").fetchone()[0] == 4


@pytest.mark.parametrize("failure_action,table", [
    (sqlite3.SQLITE_ALTER_TABLE, "relay_deliveries"),
    (sqlite3.SQLITE_INSERT, "relay_deliveries"),
    (sqlite3.SQLITE_DROP_TABLE, "relay_deliveries_legacy"),
    (sqlite3.SQLITE_UPDATE, "relay_deliveries"),
])
def test_interrupted_migration_rolls_back_schema_and_data(tmp_path, failure_action, table):
    path = tmp_path / "relay.sqlite3"
    # This is the old schema without chat scope, exercising route ALTERs too.
    with sqlite3.connect(path) as conn:
        conn.executescript("""CREATE TABLE relay_deliveries (
            source_chat_id INTEGER NOT NULL, source_message_id INTEGER NOT NULL,
            target_chat_id INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('sending', 'delivered', 'uncertain')),
            PRIMARY KEY(source_chat_id, source_message_id, target_chat_id));
            INSERT INTO relay_deliveries VALUES (9, 10, -1001, 'delivered');
            CREATE TABLE relay_message_routes (
                admin_message_id INTEGER PRIMARY KEY, user_message_id INTEGER,
                user_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, created_at REAL NOT NULL);
            INSERT INTO relay_message_routes VALUES (100, 10, 9, 701, 0);""")
        old_schema = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()

    class FailingStore(ConversationStore):
        @contextmanager
        def _connect(self):
            with super()._connect() as conn:
                def deny_migration(action, first, second, *_):
                    target = second if action == sqlite3.SQLITE_ALTER_TABLE else first
                    return sqlite3.SQLITE_DENY if action == failure_action and target == table else sqlite3.SQLITE_OK
                conn.set_authorizer(deny_migration)
                yield conn

    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        FailingStore(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall() == old_schema
        assert conn.execute("SELECT * FROM relay_deliveries").fetchall() == [(9, 10, -1001, "delivered")]
        assert conn.execute("SELECT * FROM relay_message_routes").fetchall() == [(100, 10, 9, 701, 0)]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    reopened = ConversationStore(path)
    assert reopened.delivery_records() == [(9, 10, -1001, "verified_delivered_no_route")]
    assert reopened.route_for_user_message(9, 10) == (9, 100, 701)
