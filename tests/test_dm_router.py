from pathlib import Path
from typing import Any

from tg_atoll_bridge.config import Config
from tg_atoll_bridge.dm_router import OwnerDmRouter
from tg_atoll_bridge.models import CanonicalMedia
from tg_atoll_bridge.store import Store


class _FakeTelegram:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        self.sent.append(
            {"chat_id": chat_id, "text": text, "reply_to_message_id": reply_to_message_id}
        )
        return {"message_id": 900 + len(self.sent)}


class _FakeReplySync:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    async def reply_from_owner_dm(
        self,
        *,
        target_atoll_url: str,
        markdown: str,
        media_items: list[CanonicalMedia],
        fallback_url: str,
        reply_quote_markdown: str | None = None,
        quote_urls: list[str] | None = None,
    ) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("boom")
        self.calls.append(
            {
                "target": target_atoll_url,
                "markdown": markdown,
                "media_count": len(media_items),
                "reply_quote_markdown": reply_quote_markdown,
                "quote_urls": quote_urls,
            }
        )
        return {"url": "https://atoll.example.com/p/replied-1"}


def _cfg(tmp_path: Path) -> Config:
    return Config(
        atoll_base_url="https://atoll.example.com",
        atoll_token="tok",
        telegram_bot_token="123:abc",
        telegram_channel_username="my_channel",
        telegram_channel_id=-1001,
        owner_telegram_user_id=777,
        public_mirror_base_url="https://notes.example.com",
        data_dir=tmp_path,
    )


async def test_dm_router_strict_owner_commands_replies_and_errors(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    tg = _FakeTelegram()
    sync = _FakeReplySync()

    with Store(cfg.db_path) as store:
        store.record_dm_reply_target(
            tg_dm_msg_id=501,
            target_atoll_url="https://alice.example/p/42",
            actor_domain="alice.example",
            kind="reply",
        )
        router = OwnerDmRouter(cfg, store, tg, sync)  # type: ignore[arg-type]

        # Stranger ignored
        await router.handle_message(
            {
                "message_id": 1,
                "date": 1700000000,
                "chat": {"id": 999, "type": "private"},
                "from": {"id": 999},
                "text": "/status",
            }
        )
        assert tg.sent == []

        # /status and /help
        await router.handle_message(
            {
                "message_id": 2,
                "date": 1700000000,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 777},
                "text": "/status",
            }
        )
        assert "Bridge status:" in tg.sent[-1]["text"]

        await router.handle_message(
            {
                "message_id": 3,
                "date": 1700000000,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 777},
                "text": "/help",
            }
        )
        assert "tg-atoll-bridge is active" in tg.sent[-1]["text"]

        # Reply to untracked message ignored
        await router.handle_message(
            {
                "message_id": 4,
                "date": 1700000000,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 777},
                "text": "random",
                "reply_to_message": {"message_id": 12345},
            }
        )
        assert sync.calls == []

        # Reply with photo to tracked DM #501
        await router.handle_message(
            {
                "message_id": 5,
                "date": 1700000000,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 777},
                "caption": "With image!",
                "photo": [{"file_id": "pf1", "width": 800, "height": 600, "file_size": 1000}],
                "reply_to_message": {"message_id": 501},
            }
        )
        assert sync.calls == [
            {
                "target": "https://alice.example/p/42",
                "markdown": "With image!",
                "media_count": 1,
                "reply_quote_markdown": None,
                "quote_urls": None,
            }
        ]
        assert "replied-1" in tg.sent[-1]["text"]

        # Reply with partial quote and internal channel link resolves via store
        store.record_synced_post(
            msg_ids=[10],
            media_group_id=None,
            atoll_url="https://atoll.example.com/p/10",
            content_hash="h10",
            media_ids=[],
            source="live",
            published_at="2026-01-01T00:00:00Z",
        )
        sync.calls.clear()
        await router.handle_message(
            {
                "message_id": 7,
                "date": 1700000000,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 777},
                "text": "Check https://t.me/my_channel/10",
                "quote": {"text": "Selected line"},
                "reply_to_message": {"message_id": 501},
            }
        )
        assert sync.calls == [
            {
                "target": "https://alice.example/p/42",
                "markdown": "Check https://atoll.example.com/p/10",
                "media_count": 0,
                "reply_quote_markdown": "Selected line",
                "quote_urls": ["https://atoll.example.com/p/10"],
            }
        ]

        # Error reported back to owner
        failing_router = OwnerDmRouter(cfg, store, tg, _FakeReplySync(fail=True))  # type: ignore[arg-type]
        await failing_router.handle_message(
            {
                "message_id": 6,
                "date": 1700000000,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 777},
                "text": "oops",
                "reply_to_message": {"message_id": 501},
            }
        )
        assert "Failed to reply on Atoll: boom" in tg.sent[-1]["text"]
