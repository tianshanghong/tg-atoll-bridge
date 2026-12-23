from __future__ import annotations

import logging
from typing import Any

from tg_atoll_bridge.config import Config
from tg_atoll_bridge.formatting import rewrite_markdown_urls
from tg_atoll_bridge.ports import StateRepository, TelegramGateway
from tg_atoll_bridge.sync import SyncEngine
from tg_atoll_bridge.telegram import parse_telegram_message

log = logging.getLogger(__name__)


class OwnerDmRouter:
    """Handles private Telegram messages exclusively from the configured owner."""

    def __init__(
        self,
        config: Config,
        store: StateRepository,
        telegram: TelegramGateway,
        sync_engine: SyncEngine,
    ) -> None:
        self.config = config
        self.store = store
        self.telegram = telegram
        self.sync_engine = sync_engine

    async def handle_message(self, msg: dict[str, Any]) -> None:
        sender = msg.get("from") or {}
        sender_id = sender.get("id")
        if self.config.owner_telegram_user_id is None or sender_id != self.config.owner_telegram_user_id:
            log.debug("Ignoring private message from non-owner user %s", sender_id)
            return

        chat_id = int((msg.get("chat") or {}).get("id", sender_id))
        text = str(msg.get("text") or "").strip()

        if text.startswith("/status"):
            st = self.store.stats()
            await self.telegram.send_message(
                chat_id,
                f"Bridge status:\n"
                f"- Synced Atoll posts: {st['synced_atoll_posts']}\n"
                f"- Mapped TG msg IDs: {st['synced_message_ids']}\n"
                f"- Notifications sent: {st['notified_events']}\n"
                f"- Reply targets tracked: {st['dm_reply_targets']}",
            )
            return

        if text.startswith("/help") or text.startswith("/start"):
            await self.telegram.send_message(
                chat_id,
                "tg-atoll-bridge is active.\n"
                "- New posts in your channel sync to Atoll.\n"
                "- Reply to any Atoll notification DM to post a reply on Atoll.\n"
                "- Send /status to check sync counts.",
            )
            return

        reply_to = msg.get("reply_to_message")
        if not isinstance(reply_to, dict) or not reply_to.get("message_id"):
            return

        reply_msg_id = int(reply_to["message_id"])
        target = self.store.lookup_dm_reply_target(reply_msg_id)
        if target is None:
            return

        parsed = parse_telegram_message(msg, self.config, source="owner_dm_reply")
        url_rewrites: dict[str, str] = {}
        resolved_quotes: list[str] = []
        for raw_url, target_id in parsed.internal_quote_links:
            mapped = self.store.lookup_atoll_url(target_id)
            if not mapped:
                continue
            url_rewrites[raw_url] = mapped
            if mapped != target.target_atoll_url and mapped not in resolved_quotes:
                resolved_quotes.append(mapped)
        if (
            parsed.quote_url
            and parsed.quote_url != target.target_atoll_url
            and parsed.quote_url not in resolved_quotes
        ):
            resolved_quotes.append(parsed.quote_url)
        reply_md = rewrite_markdown_urls(parsed.markdown, url_rewrites)
        reply_quote_md = (
            rewrite_markdown_urls(parsed.reply_quote_markdown, url_rewrites)
            if parsed.reply_quote_markdown
            else None
        )
        try:
            created = await self.sync_engine.reply_from_owner_dm(
                target_atoll_url=target.target_atoll_url,
                markdown=reply_md,
                media_items=parsed.media,
                fallback_url=target.target_atoll_url,
                reply_quote_markdown=reply_quote_md,
                quote_urls=resolved_quotes or None,
            )
            reply_url = str(created.get("url") or "")
            await self.telegram.send_message(
                chat_id,
                f"✅ Replied on Atoll:\n{reply_url}" if reply_url else "✅ Replied on Atoll.",
                reply_to_message_id=int(msg["message_id"]),
            )
        except Exception as exc:
            log.exception("Failed posting owner DM reply to %s", target.target_atoll_url)
            await self.telegram.send_message(
                chat_id,
                f"❌ Failed to reply on Atoll: {exc}",
                reply_to_message_id=int(msg["message_id"]),
            )
