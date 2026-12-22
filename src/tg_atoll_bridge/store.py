from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SyncedPostRecord:
    tg_msg_id: int
    media_group_id: str | None
    atoll_url: str
    content_hash: str
    media_ids: list[str]
    source: str
    published_at: str
    synced_at: int
    media_fingerprint: str = ""


@dataclass(frozen=True)
class DmReplyTarget:
    tg_dm_msg_id: int
    target_atoll_url: str
    actor_domain: str | None
    kind: str
    created_at: int


class Store:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS synced_posts (
                tg_msg_id INTEGER PRIMARY KEY,
                media_group_id TEXT,
                atoll_url TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                media_ids_json TEXT NOT NULL,
                media_fingerprint TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL,
                published_at TEXT NOT NULL,
                synced_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_synced_posts_atoll_url
                ON synced_posts(atoll_url);

            CREATE TABLE IF NOT EXISTS bot_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notified_events (
                notification_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                tg_dm_msg_id INTEGER,
                PRIMARY KEY (notification_id, created_at)
            );

            CREATE TABLE IF NOT EXISTS dm_reply_map (
                tg_dm_msg_id INTEGER PRIMARY KEY,
                target_atoll_url TEXT NOT NULL,
                actor_domain TEXT,
                kind TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            """
        )
        self._conn.commit()
        self._migrate_schema()

    def _migrate_schema(self) -> None:
        cols = {
            str(row["name"])
            for row in self._conn.execute("PRAGMA table_info(synced_posts)").fetchall()
        }
        if "media_fingerprint" not in cols:
            self._conn.execute(
                "ALTER TABLE synced_posts ADD COLUMN media_fingerprint TEXT NOT NULL DEFAULT ''"
            )
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _row_to_synced(self, row: sqlite3.Row) -> SyncedPostRecord:
        return SyncedPostRecord(
            tg_msg_id=int(row["tg_msg_id"]),
            media_group_id=row["media_group_id"],
            atoll_url=str(row["atoll_url"]),
            content_hash=str(row["content_hash"]),
            media_ids=list(json.loads(row["media_ids_json"])),
            media_fingerprint=str(row["media_fingerprint"] or ""),
            source=str(row["source"]),
            published_at=str(row["published_at"]),
            synced_at=int(row["synced_at"]),
        )

    def get_synced(self, tg_msg_id: int) -> SyncedPostRecord | None:
        row = self._conn.execute(
            "SELECT * FROM synced_posts WHERE tg_msg_id = ?", (tg_msg_id,)
        ).fetchone()
        return None if row is None else self._row_to_synced(row)

    def lookup_atoll_url(self, tg_msg_id: int) -> str | None:
        row = self._conn.execute(
            "SELECT atoll_url FROM synced_posts WHERE tg_msg_id = ?", (tg_msg_id,)
        ).fetchone()
        return None if row is None else str(row["atoll_url"])

    def find_by_atoll_url(self, atoll_url: str) -> list[SyncedPostRecord]:
        rows = self._conn.execute(
            "SELECT * FROM synced_posts WHERE atoll_url = ? ORDER BY tg_msg_id ASC",
            (atoll_url,),
        ).fetchall()
        return [self._row_to_synced(r) for r in rows]

    def get_album_msg_ids(self, atoll_url: str) -> list[int]:
        rows = self._conn.execute(
            "SELECT tg_msg_id FROM synced_posts WHERE atoll_url = ? ORDER BY tg_msg_id ASC",
            (atoll_url,),
        ).fetchall()
        return [int(r["tg_msg_id"]) for r in rows]

    def record_synced_post(
        self,
        *,
        msg_ids: list[int],
        media_group_id: str | None,
        atoll_url: str,
        content_hash: str,
        media_ids: list[str],
        source: str,
        published_at: str,
        media_fingerprint: str = "",
        synced_at: int | None = None,
    ) -> None:
        ts = int(time.time() * 1000) if synced_at is None else synced_at
        media_json = json.dumps(media_ids)
        unique_ids = sorted(set(msg_ids))
        with self._conn:
            for mid in unique_ids:
                self._conn.execute(
                    """
                    INSERT INTO synced_posts (
                        tg_msg_id, media_group_id, atoll_url, content_hash,
                        media_ids_json, media_fingerprint, source, published_at, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(tg_msg_id) DO UPDATE SET
                        media_group_id = excluded.media_group_id,
                        atoll_url = excluded.atoll_url,
                        content_hash = excluded.content_hash,
                        media_ids_json = excluded.media_ids_json,
                        media_fingerprint = excluded.media_fingerprint,
                        source = excluded.source,
                        published_at = excluded.published_at,
                        synced_at = excluded.synced_at
                    """,
                    (
                        mid,
                        media_group_id,
                        atoll_url,
                        content_hash,
                        media_json,
                        media_fingerprint,
                        source,
                        published_at,
                        ts,
                    ),
                )

    def get_state(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM bot_state WHERE key = ?", (key,)
        ).fetchone()
        return None if row is None else str(row["value"])

    def set_state(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO bot_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def is_notified(self, notification_id: int, created_at: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM notified_events WHERE notification_id = ? AND created_at = ?",
            (notification_id, created_at),
        ).fetchone()
        return row is not None

    def record_notified(
        self, notification_id: int, created_at: str, tg_dm_msg_id: int | None = None
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO notified_events (notification_id, created_at, tg_dm_msg_id)
                VALUES (?, ?, ?)
                """,
                (notification_id, created_at, tg_dm_msg_id),
            )

    def record_dm_reply_target(
        self,
        *,
        tg_dm_msg_id: int,
        target_atoll_url: str,
        actor_domain: str | None,
        kind: str,
        created_at: int | None = None,
    ) -> None:
        ts = int(time.time() * 1000) if created_at is None else created_at
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO dm_reply_map (
                    tg_dm_msg_id, target_atoll_url, actor_domain, kind, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (tg_dm_msg_id, target_atoll_url, actor_domain, kind, ts),
            )

    def lookup_dm_reply_target(self, tg_dm_msg_id: int) -> DmReplyTarget | None:
        row = self._conn.execute(
            "SELECT * FROM dm_reply_map WHERE tg_dm_msg_id = ?", (tg_dm_msg_id,)
        ).fetchone()
        if row is None:
            return None
        return DmReplyTarget(
            tg_dm_msg_id=int(row["tg_dm_msg_id"]),
            target_atoll_url=str(row["target_atoll_url"]),
            actor_domain=row["actor_domain"],
            kind=str(row["kind"]),
            created_at=int(row["created_at"]),
        )

    def stats(self) -> dict[str, object]:
        msg_rows = int(self._conn.execute("SELECT COUNT(*) FROM synced_posts").fetchone()[0])
        unique_posts = int(
            self._conn.execute("SELECT COUNT(DISTINCT atoll_url) FROM synced_posts").fetchone()[0]
        )
        notified = int(self._conn.execute("SELECT COUNT(*) FROM notified_events").fetchone()[0])
        reply_targets = int(self._conn.execute("SELECT COUNT(*) FROM dm_reply_map").fetchone()[0])
        return {
            "synced_message_ids": msg_rows,
            "synced_atoll_posts": unique_posts,
            "notified_events": notified,
            "dm_reply_targets": reply_targets,
            "last_update_id": self.get_state("last_update_id"),
            "notifications_seeded": self.get_state("notifications_seeded"),
            "initial_backfill_done": self.get_state("initial_backfill_done"),
        }
