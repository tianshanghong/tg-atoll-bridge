import sqlite3
from pathlib import Path

from tg_atoll_bridge.store import Store


def test_album_mapping_and_lookup(tmp_path: Path) -> None:
    with Store(tmp_path / "bridge.db") as store:
        store.record_synced_post(
            msg_ids=[10, 11, 12],
            media_group_id="grp-1",
            atoll_url="https://atoll.example.com/p/abc",
            content_hash="hash1",
            media_ids=["m1", "m2", "m3"],
            source="live",
            published_at="2026-01-01T00:00:00Z",
        )
        assert store.lookup_atoll_url(10) == "https://atoll.example.com/p/abc"
        assert store.lookup_atoll_url(12) == "https://atoll.example.com/p/abc"
        assert store.lookup_atoll_url(99) is None
        assert len(store.find_by_atoll_url("https://atoll.example.com/p/abc")) == 3
        stats = store.stats()
        assert stats["synced_message_ids"] == 3
        assert stats["synced_atoll_posts"] == 1


def test_state_notifications_and_dm_reply_map(tmp_path: Path) -> None:
    with Store(tmp_path / "bridge.db") as store:
        assert store.get_state("last_update_id") is None
        store.set_state("last_update_id", "42")
        assert store.get_state("last_update_id") == "42"

        # Reaction notifications share ID and bump created_at when someone new reacts
        assert not store.is_notified(7, "2026-01-01T00:00:00Z")
        store.record_notified(7, "2026-01-01T00:00:00Z", 1001)
        assert store.is_notified(7, "2026-01-01T00:00:00Z")
        assert not store.is_notified(7, "2026-01-02T00:00:00Z")

        store.record_dm_reply_target(
            tg_dm_msg_id=1001,
            target_atoll_url="https://alice.example/p/9",
            actor_domain="alice.example",
            kind="reply",
        )
        target = store.lookup_dm_reply_target(1001)
        assert target is not None
        assert target.target_atoll_url == "https://alice.example/p/9"
        assert target.actor_domain == "alice.example"


def test_store_migrates_legacy_db_missing_media_fingerprint(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE synced_posts (
            tg_msg_id INTEGER PRIMARY KEY,
            media_group_id TEXT,
            atoll_url TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            media_ids_json TEXT NOT NULL,
            source TEXT NOT NULL,
            published_at TEXT NOT NULL,
            synced_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO synced_posts VALUES (
            1, NULL, 'https://atoll.example.com/p/1', 'oldhash', '["m1"]', 'live', '2026-01-01T00:00:00Z', 100
        )
        """
    )
    conn.commit()
    conn.close()

    with Store(db_path) as store:
        rec = store.get_synced(1)
        assert rec is not None
        assert rec.media_fingerprint == ""
        assert store.get_album_msg_ids("https://atoll.example.com/p/1") == [1]

        store.record_synced_post(
            msg_ids=[2, 3],
            media_group_id="g2",
            atoll_url="https://atoll.example.com/p/2",
            content_hash="h2",
            media_ids=["m2", "m3"],
            media_fingerprint="fp-23",
            source="live",
            published_at="2026-01-02T00:00:00Z",
        )
        rec2 = store.get_synced(2)
        assert rec2 is not None and rec2.media_fingerprint == "fp-23"
        assert store.get_album_msg_ids("https://atoll.example.com/p/2") == [2, 3]

