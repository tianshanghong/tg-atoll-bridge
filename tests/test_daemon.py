import asyncio
import json
from pathlib import Path

import httpx
import respx

from tg_atoll_bridge.atoll import AtollClient
from tg_atoll_bridge.config import Config
from tg_atoll_bridge.daemon import BridgeDaemon
from tg_atoll_bridge.models import CanonicalPost
from tg_atoll_bridge.store import Store
from tg_atoll_bridge.sync import SyncEngine
from tg_atoll_bridge.telegram import TelegramClient


def _cfg(tmp_path: Path) -> Config:
    return Config(
        atoll_base_url="https://atoll.example.com",
        atoll_token="secret-token",
        telegram_bot_token="123:abc",
        telegram_channel_username="my_channel",
        telegram_channel_id=-100555,
        owner_telegram_user_id=777,
        public_mirror_base_url="https://notes.example.com",
        data_dir=tmp_path,
        album_debounce_seconds=0.05,
        notify_poll_seconds=1,
    )


@respx.mock
async def test_daemon_album_debounce_and_edit(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    creates: list[dict] = []
    updates: list[dict] = []

    respx.post("https://atoll.example.com/api/post_create").mock(
        side_effect=lambda req: (
            creates.append(json.loads(req.content)),
            httpx.Response(200, json={"url": f"https://atoll.example.com/p/{len(creates)}"}),
        )[1]
    )
    respx.post("https://atoll.example.com/api/post_update").mock(
        side_effect=lambda req: (
            updates.append(json.loads(req.content)),
            httpx.Response(200, json={"url": json.loads(req.content)["url"]}),
        )[1]
    )

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine)

            # Two album messages arrive with same media_group_id
            await daemon.process_update(
                {
                    "update_id": 1,
                    "channel_post": {
                        "message_id": 100,
                        "date": 1700000000,
                        "media_group_id": "album-1",
                        "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                        "text": "First album",
                    },
                }
            )
            await daemon.process_update(
                {
                    "update_id": 2,
                    "channel_post": {
                        "message_id": 101,
                        "date": 1700000000,
                        "media_group_id": "album-1",
                        "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                        "text": "",
                    },
                }
            )
            await asyncio.sleep(0.15)
            assert len(creates) == 1
            assert store.lookup_atoll_url(100) == "https://atoll.example.com/p/1"
            assert store.lookup_atoll_url(101) == "https://atoll.example.com/p/1"

            # Edit of primary message updates the existing Atoll post
            await daemon.process_update(
                {
                    "update_id": 3,
                    "edited_channel_post": {
                        "message_id": 100,
                        "date": 1700000000,
                        "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                        "text": "First album updated",
                    },
                }
            )
            assert len(updates) == 1
            assert updates[0]["url"] == "https://atoll.example.com/p/1"
            assert updates[0]["content"] == "First album updated"
            assert store.get_state("last_update_id") == "3"


@respx.mock
async def test_daemon_notifications_seed_reply_and_ignore_stranger(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    sent_dms: list[dict] = []
    atoll_creates: list[dict] = []

    notif_batches = [
        # First poll: seed only (no DM sent)
        {
            "notifications": [
                {
                    "id": 1,
                    "kind": "follow",
                    "actor": {"domain": "old.example", "name": "Old"},
                    "created_at": "2026-01-01T00:00:00Z",
                }
            ]
        },
        # Second poll: new reply arrives
        {
            "notifications": [
                {
                    "id": 2,
                    "kind": "reply",
                    "actor": {"domain": "alice.example", "name": "Alice"},
                    "post": {"url": "https://alice.example/p/42", "content": "Great point!"},
                    "created_at": "2026-01-02T00:00:00Z",
                },
                {
                    "id": 1,
                    "kind": "follow",
                    "actor": {"domain": "old.example", "name": "Old"},
                    "created_at": "2026-01-01T00:00:00Z",
                },
            ]
        },
        # Third poll: reaction notification ID 10 bumped created_at -> re-notify
        {
            "notifications": [
                {
                    "id": 10,
                    "kind": "reaction",
                    "actor": {"domain": "bob.example", "name": "Bob"},
                    "reactors": [{"person": {"domain": "bob.example", "name": "Bob"}, "emoji": "🔥"}],
                    "target": {"url": "https://atoll.example.com/p/1", "content": "My note"},
                    "created_at": "2026-01-03T00:00:00Z",
                }
            ]
        },
    ]
    poll_idx = 0

    def _notif_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal poll_idx
        payload = notif_batches[min(poll_idx, len(notif_batches) - 1)]
        poll_idx += 1
        return httpx.Response(200, json=payload)

    def _tg_send(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        sent_dms.append(body)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 500 + len(sent_dms)}})

    def _atoll_create(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        atoll_creates.append(body)
        return httpx.Response(200, json={"url": "https://atoll.example.com/p/reply1"})

    respx.post("https://atoll.example.com/api/notifications_list").mock(side_effect=_notif_handler)
    respx.post("https://api.telegram.org/bot123:abc/sendMessage").mock(side_effect=_tg_send)
    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_atoll_create)

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine)

            # Seed
            assert await daemon.poll_notifications_once() == 0
            assert len(sent_dms) == 0

            # New reply -> DM #501 tracked for reply
            assert await daemon.poll_notifications_once() == 1
            assert len(sent_dms) == 1
            assert "alice.example" in sent_dms[0]["text"]

            # Stranger DM trying to reply to #501 MUST be ignored
            await daemon.process_update(
                {
                    "update_id": 10,
                    "message": {
                        "message_id": 900,
                        "date": 1700000010,
                        "chat": {"id": 888, "type": "private"},
                        "from": {"id": 888},
                        "text": "I am an attacker",
                        "reply_to_message": {"message_id": 501},
                    },
                }
            )
            assert len(atoll_creates) == 0

            # Owner replies to #501 -> posts reply to Alice on Atoll
            await daemon.process_update(
                {
                    "update_id": 11,
                    "message": {
                        "message_id": 901,
                        "date": 1700000020,
                        "chat": {"id": 777, "type": "private"},
                        "from": {"id": 777},
                        "text": "Thanks Alice!",
                        "reply_to_message": {"message_id": 501},
                    },
                }
            )
            assert len(atoll_creates) == 1
            assert atoll_creates[0]["content"] == "Thanks Alice!"
            assert atoll_creates[0]["refs"] == [{"rel": "reply", "url": "https://alice.example/p/42"}]
            assert "audience" not in atoll_creates[0]
            assert "Replied on Atoll" in sent_dms[-1]["text"]

            # Reaction notification delivers DM #503
            assert await daemon.poll_notifications_once() == 1
            assert "Bob" in sent_dms[-1]["text"]


@respx.mock
async def test_daemon_offset_watermark_protects_transient_5xx_and_advances_4xx(
    tmp_path: Path,
) -> None:
    cfg = _cfg(tmp_path)
    attempts = 0

    def _create_5xx_then_4xx(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            return httpx.Response(503, text="Atoll down")
        return httpx.Response(400, text="Bad payload")

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create_5xx_then_4xx)

    with Store(cfg.db_path) as store:
        store.set_state("last_update_id", "10")
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token, max_retries=1) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine)

            # Transient 5xx MUST NOT advance last_update_id (prevents silent loss)
            await daemon.process_update(
                {
                    "update_id": 11,
                    "channel_post": {
                        "message_id": 300,
                        "date": 1700000000,
                        "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                        "text": "Retry me",
                    },
                }
            )
            assert store.get_state("last_update_id") == "10"

            # Permanent 4xx logs and DOES advance last_update_id (prevents poison-pill deadlock)
            attempts = 3
            await daemon.process_update(
                {
                    "update_id": 12,
                    "channel_post": {
                        "message_id": 301,
                        "date": 1700000000,
                        "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                        "text": "Bad request",
                    },
                }
            )
            assert store.get_state("last_update_id") == "12"


@respx.mock
async def test_daemon_redelivered_album_update_is_not_rebuffered(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg = Config(**{**cfg.__dict__, "album_debounce_seconds": 0.15})
    creates: list[dict] = []

    def _create(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        creates.append(body)
        return httpx.Response(200, json={"url": f"https://atoll.example.com/p/{len(creates)}"})

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create)

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine)

            first = {
                "update_id": 60,
                "channel_post": {
                    "message_id": 600,
                    "date": 1700000000,
                    "media_group_id": "g-redeliver",
                    "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                    "text": "Album once",
                },
            }
            second = {
                "update_id": 61,
                "channel_post": {
                    "message_id": 601,
                    "date": 1700000000,
                    "media_group_id": "g-redeliver",
                    "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                    "text": "",
                },
            }
            await daemon.process_update(first)
            # Telegram redelivers the unacknowledged update while the watermark is held.
            await daemon.process_update(first)
            await daemon.process_update(second)
            assert store.get_state("last_update_id") is None
            await asyncio.sleep(0.35)
            assert len(creates) == 1
            assert creates[0]["content"] == "Album once"
            assert store.get_state("last_update_id") == "61"


@respx.mock
async def test_daemon_transient_album_failure_allows_redelivery_retry(tmp_path: Path) -> None:
    cfg = Config(**{**_cfg(tmp_path).__dict__, "album_debounce_seconds": 0.05})
    attempts = 0
    creates: list[dict] = []

    def _create(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="Atoll down")  # transient
        body = json.loads(req.content)
        creates.append(body)
        return httpx.Response(200, json={"url": "https://atoll.example.com/p/retry"})

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create)

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token, max_retries=1) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine)
            update = {
                "update_id": 70,
                "channel_post": {
                    "message_id": 700,
                    "date": 1700000000,
                    "media_group_id": "g-fail",
                    "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                    "text": "Good after retry",
                },
            }
            await daemon.process_update(update)
            await asyncio.sleep(0.15)
            # Transient failure holds the persisted watermark.
            assert store.get_state("last_update_id") is None
            assert attempts == 1
            # Telegram redelivers the same unacknowledged update; retry succeeds.
            await daemon.process_update(update)
            await asyncio.sleep(0.15)
            assert len(creates) == 1
            assert creates[0]["content"] == "Good after retry"
            assert store.get_state("last_update_id") == "70"


@respx.mock
async def test_daemon_holds_offset_watermark_until_album_flushes(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    respx.post("https://atoll.example.com/api/post_create").mock(
        return_value=httpx.Response(200, json={"url": "https://atoll.example.com/p/alb1"})
    )

    with Store(cfg.db_path) as store:
        store.set_state("last_update_id", "49")
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine)

            await daemon.process_update(
                {
                    "update_id": 50,
                    "channel_post": {
                        "message_id": 400,
                        "date": 1700000000,
                        "media_group_id": "g-wm",
                        "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                        "text": "Album watermark",
                    },
                }
            )
            await daemon.process_update(
                {
                    "update_id": 51,
                    "channel_post": {
                        "message_id": 401,
                        "date": 1700000000,
                        "media_group_id": "g-wm",
                        "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                        "text": "",
                    },
                }
            )
            # While album is buffered, watermark must NOT advance past 49
            assert store.get_state("last_update_id") == "49"

            await asyncio.sleep(0.15)
            # After successful flush, watermark advances to 51
            assert store.get_state("last_update_id") == "51"


@respx.mock
async def test_startup_backfill_disabled_by_default(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    calls = 0

    async def _fetcher(**_kwargs: object) -> list[CanonicalPost]:
        nonlocal calls
        calls += 1
        return []

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine, backfill_fetcher=_fetcher)
            assert await daemon.run_startup_backfill() is True
            assert calls == 0
            assert store.get_state("initial_backfill_done") is None


@respx.mock
async def test_startup_backfill_runs_once_respects_limit_and_skips_restart(
    tmp_path: Path,
) -> None:
    cfg = Config(
        **{
            **_cfg(tmp_path).__dict__,
            "auto_backfill_on_start": "web",
            "auto_backfill_delay": 0.0,
            "auto_backfill_limit": 2,
        }
    )
    history = [
        CanonicalPost(msg_ids=[1], primary_msg_id=1, published_at="2026-01-01T00:00:00Z", markdown="Old 1"),
        CanonicalPost(msg_ids=[2], primary_msg_id=2, published_at="2026-01-02T00:00:00Z", markdown="Keep 2"),
        CanonicalPost(msg_ids=[3], primary_msg_id=3, published_at="2026-01-03T00:00:00Z", markdown="Keep 3"),
    ]
    fetch_calls = 0
    created: list[str] = []

    async def _fetcher(**_kwargs: object) -> list[CanonicalPost]:
        nonlocal fetch_calls
        fetch_calls += 1
        return list(history)

    respx.post("https://atoll.example.com/api/post_list").mock(
        return_value=httpx.Response(200, json={"posts": [], "next": ""})
    )

    def _create(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        created.append(body["content"])
        return httpx.Response(200, json={"url": f"https://atoll.example.com/p/{len(created)}"})

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create)

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine, backfill_fetcher=_fetcher)
            assert await daemon.run_startup_backfill() is True
            # Selects the 2 newest posts, synced oldest -> newest
            assert created == ["Keep 2", "Keep 3"]
            assert fetch_calls == 1
            assert store.get_state("initial_backfill_done") == "web"

            # Second startup skips fetcher entirely
            assert await daemon.run_startup_backfill() is True
            assert fetch_calls == 1


@respx.mock
async def test_startup_backfill_stop_interrupt_and_resume(tmp_path: Path) -> None:
    cfg = Config(
        **{
            **_cfg(tmp_path).__dict__,
            "auto_backfill_on_start": "web",
            "auto_backfill_delay": 0.0,
        }
    )
    history = [
        CanonicalPost(msg_ids=[10], primary_msg_id=10, published_at="2026-02-01T00:00:00Z", markdown="P10"),
        CanonicalPost(msg_ids=[11], primary_msg_id=11, published_at="2026-02-02T00:00:00Z", markdown="P11"),
        CanonicalPost(msg_ids=[12], primary_msg_id=12, published_at="2026-02-03T00:00:00Z", markdown="P12"),
    ]
    created: list[str] = []
    daemon_ref: list[BridgeDaemon] = []

    async def _fetcher(**_kwargs: object) -> list[CanonicalPost]:
        return list(history)

    respx.post("https://atoll.example.com/api/post_list").mock(
        return_value=httpx.Response(200, json={"posts": [], "next": ""})
    )

    def _create(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        created.append(body["content"])
        if len(created) == 1 and daemon_ref:
            daemon_ref[0].request_stop()
        return httpx.Response(200, json={"url": f"https://atoll.example.com/p/{len(created)}"})

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create)

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            d1 = BridgeDaemon(cfg, store, atoll, tg, engine, backfill_fetcher=_fetcher)
            daemon_ref.append(d1)
            assert await d1.run_startup_backfill() is False
            assert created == ["P10"]
            assert store.get_state("initial_backfill_done") is None

            # Resume finishes remaining posts without duplicating P10
            d2 = BridgeDaemon(cfg, store, atoll, tg, engine, backfill_fetcher=_fetcher)
            assert await d2.run_startup_backfill() is True
            assert created == ["P10", "P11", "P12"]
            assert store.get_state("initial_backfill_done") == "web"


@respx.mock
async def test_startup_backfill_skips_4xx_and_raises_5xx(tmp_path: Path) -> None:
    cfg = Config(
        **{
            **_cfg(tmp_path).__dict__,
            "auto_backfill_on_start": "web",
            "auto_backfill_delay": 0.0,
        }
    )
    history = [
        CanonicalPost(msg_ids=[20], primary_msg_id=20, published_at="2026-03-01T00:00:00Z", markdown="Bad400"),
        CanonicalPost(msg_ids=[21], primary_msg_id=21, published_at="2026-03-02T00:00:00Z", markdown="Good21"),
    ]
    mode = "4xx"

    async def _fetcher(**_kwargs: object) -> list[CanonicalPost]:
        return list(history)

    respx.post("https://atoll.example.com/api/post_list").mock(
        return_value=httpx.Response(200, json={"posts": [], "next": ""})
    )

    def _create(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if mode == "4xx" and body["content"] == "Bad400":
            return httpx.Response(400, text="Bad payload")
        if mode == "5xx":
            return httpx.Response(503, text="Atoll unavailable")
        return httpx.Response(200, json={"url": "https://atoll.example.com/p/21"})

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create)

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token, max_retries=1) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            d1 = BridgeDaemon(cfg, store, atoll, tg, engine, backfill_fetcher=_fetcher)
            assert await d1.run_startup_backfill() is True
            assert store.get_state("initial_backfill_done") == "web"
            assert store.lookup_atoll_url(21) == "https://atoll.example.com/p/21"

    # Transient 5xx raises and does NOT mark initial_backfill_done
    mode = "5xx"
    with Store(tmp_path / "db2.sqlite") as store2:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token, max_retries=1) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine2 = SyncEngine(cfg, store2, atoll, telegram=tg)
            d2 = BridgeDaemon(cfg, store2, atoll, tg, engine2, backfill_fetcher=_fetcher)
            try:
                await d2.run_startup_backfill()
                raise AssertionError("Expected transient AtollError")
            except Exception as exc:
                assert "503" in str(exc)
            assert store2.get_state("initial_backfill_done") is None


@respx.mock
async def test_daemon_skipped_empty_logs_unexpected_message_keys(
    tmp_path: Path, caplog: object
) -> None:
    import logging

    import pytest

    assert isinstance(caplog, pytest.LogCaptureFixture)
    cfg = _cfg(tmp_path)
    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            daemon = BridgeDaemon(cfg, store, atoll, tg, engine)
            with caplog.at_level(logging.INFO, logger="tg_atoll_bridge.daemon"):
                await daemon.process_update(
                    {
                        "update_id": 99,
                        "channel_post": {
                            "message_id": 464,
                            "date": 1798668867,
                            "chat": {"id": -100555, "username": "my_channel", "type": "channel"},
                            "story": {"id": 1},
                        },
                    }
                )
    assert any(
        "skipped_empty" in rec.getMessage() and "story" in rec.getMessage()
        for rec in caplog.records
    )


