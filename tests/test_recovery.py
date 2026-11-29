from __future__ import annotations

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
    assert store.delivery_records() == []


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
    assert store.delivery_records(state="delivered") == [(9, 10, -1001, "delivered")]
    assert "No automatic replay" in capsys.readouterr().out
