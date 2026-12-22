from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from typing import Any

from tg_atoll_bridge.atoll import AtollClient
from tg_atoll_bridge.config import Config
from tg_atoll_bridge.models import CanonicalPost
from tg_atoll_bridge.store import Store
from tg_atoll_bridge.sync import SyncEngine
from tg_atoll_bridge.telegram import TelegramClient, merge_album_posts, parse_telegram_message

log = logging.getLogger(__name__)

_REPLYABLE_KINDS = {"reply", "quote", "mention", "outside_mention"}

_KIND_LABELS = {
    "reply": "💬 Reply",
    "quote": "🔁 Quote",
    "mention": "📣 Mention",
    "outside_mention": "🌐 Outside mention",
    "reaction": "❤️ Reaction",
    "follow": "👤 New follower",
    "invite": "👥 Group invite",
    "join_request": "🚪 Join request",
    "member_joined": "➕ Member joined",
    "member_left": "➖ Member left",
    "group_joined": "✅ Joined group",
    "moved": "🚚 Account moved",
}


def _actor_label(actor: dict[str, Any] | None) -> str:
    if not isinstance(actor, dict):
        return "someone"
    name = str(actor.get("name") or "").strip()
    domain = str(actor.get("domain") or "").strip()
    if name and domain:
        return f"{name} (@{domain})"
    return f"@{domain}" if domain else (name or "someone")


def _extract_reply_target_url(notification: dict[str, Any]) -> str | None:
    kind = str(notification.get("kind") or "")
    if kind not in _REPLYABLE_KINDS:
        return None
    if kind == "outside_mention":
        return str(notification.get("url") or "") or None
    post = notification.get("post")
    if isinstance(post, dict) and post.get("url"):
        return str(post["url"])
    return None


def format_notification_dm(notification: dict[str, Any]) -> tuple[str, str | None]:
    kind = str(notification.get("kind") or "event")
    header = _KIND_LABELS.get(kind, f"🔔 {kind}")
    actor = _actor_label(notification.get("actor"))

    lines = [f"{header} from {actor}"]

    if kind == "reaction":
        reactors = notification.get("reactors") or []
        if reactors:
            summary = ", ".join(
                f"{r.get('emoji', '')} @{r.get('domain', '?')}" for r in reactors[:6]
            )
            lines.append(summary)
        target = notification.get("target")
        if isinstance(target, dict) and target.get("url"):
            excerpt = str(target.get("content") or "").strip().replace("\n", " ")[:120]
            if excerpt:
                lines.append(f"On: {excerpt}")
            lines.append(str(target["url"]))
    elif kind == "moved":
        moved_to = str(notification.get("moved_to") or "")
        if moved_to:
            lines.append(f"Moved to: @{moved_to}")
    else:
        post = notification.get("post")
        if isinstance(post, dict):
            excerpt = str(post.get("content") or "").strip()[:500]
            if excerpt:
                lines.append("")
                lines.append(excerpt)
            if post.get("url"):
                lines.append("")
                lines.append(str(post["url"]))
        elif notification.get("url"):
            lines.append(str(notification["url"]))

        group = notification.get("group")
        if isinstance(group, dict) and group.get("name"):
            lines.append(f"Group: {group['name']}")

    target_url = _extract_reply_target_url(notification)
    if target_url:
        lines.append("")
        lines.append("↩️ Reply to this message to reply on Atoll.")

    return "\n".join(lines), target_url


class BridgeDaemon:
    def __init__(
        self,
        config: Config,
        store: Store,
        atoll: AtollClient,
        telegram: TelegramClient,
        sync_engine: SyncEngine,
    ) -> None:
        self.config = config
        self.store = store
        self.atoll = atoll
        self.telegram = telegram
        self.sync_engine = sync_engine
        self._albums: dict[str, list[CanonicalPost]] = {}
        self._album_tasks: dict[str, asyncio.Task[None]] = {}
        self._stop_event = asyncio.Event()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _matches_channel(self, msg: dict[str, Any]) -> bool:
        chat = msg.get("chat") or {}
        if self.config.telegram_channel_id is not None:
            return int(chat.get("id", 0)) == self.config.telegram_channel_id
        username = str(chat.get("username") or "").lstrip("@").lower()
        return username == self.config.telegram_channel_username.lower()

    async def _flush_album(self, group_id: str) -> None:
        posts = self._albums.pop(group_id, [])
        self._album_tasks.pop(group_id, None)
        if not posts:
            return
        merged = merge_album_posts(posts)
        try:
            res = await self.sync_engine.sync_post(merged)
            log.info("Album %s (%s) -> %s %s", group_id, merged.msg_ids, res.status, res.atoll_url or "")
        except Exception:
            log.exception("Failed syncing album %s (%s)", group_id, merged.msg_ids)

    async def _debounced_flush_album(self, group_id: str) -> None:
        await asyncio.sleep(self.config.album_debounce_seconds)
        await self._flush_album(group_id)

    async def flush_all_albums(self) -> None:
        for task in list(self._album_tasks.values()):
            task.cancel()
        self._album_tasks.clear()
        for group_id in list(self._albums.keys()):
            await self._flush_album(group_id)

    async def _handle_channel_post(self, msg: dict[str, Any]) -> None:
        if not self._matches_channel(msg):
            log.debug("Ignoring channel_post from unrelated chat %s", msg.get("chat"))
            return
        post = parse_telegram_message(msg, self.config, source="live")
        if post.media_group_id:
            gid = post.media_group_id
            self._albums.setdefault(gid, []).append(post)
            existing_task = self._album_tasks.pop(gid, None)
            if existing_task is not None:
                existing_task.cancel()
            self._album_tasks[gid] = asyncio.create_task(self._debounced_flush_album(gid))
            return

        res = await self.sync_engine.sync_post(post)
        log.info("Channel post %d -> %s %s", post.primary_msg_id, res.status, res.atoll_url or "")

    async def _handle_edited_channel_post(self, msg: dict[str, Any]) -> None:
        if not self._matches_channel(msg):
            return
        post = parse_telegram_message(msg, self.config, source="live_edit")
        if self.store.get_synced(post.primary_msg_id) is None:
            log.debug("Skipping edit for unsynced message %d", post.primary_msg_id)
            return
        res = await self.sync_engine.sync_post(post, update_existing=True)
        log.info("Edited post %d -> %s %s", post.primary_msg_id, res.status, res.atoll_url or "")

    async def _handle_private_message(self, msg: dict[str, Any]) -> None:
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
        try:
            created = await self.sync_engine.reply_from_owner_dm(
                target_atoll_url=target.target_atoll_url,
                markdown=parsed.markdown,
                media_items=parsed.media,
                fallback_url=target.target_atoll_url,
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

    async def process_update(self, update: dict[str, Any]) -> None:
        update_id = int(update["update_id"])
        try:
            if isinstance(update.get("channel_post"), dict):
                await self._handle_channel_post(update["channel_post"])
            elif isinstance(update.get("edited_channel_post"), dict):
                await self._handle_edited_channel_post(update["edited_channel_post"])
            elif isinstance(update.get("message"), dict):
                msg = update["message"]
                if (msg.get("chat") or {}).get("type") == "private":
                    await self._handle_private_message(msg)
        except Exception:
            log.exception("Error processing update %d", update_id)
        finally:
            self.store.set_state("last_update_id", str(update_id))

    async def poll_notifications_once(self) -> int:
        if self.config.owner_telegram_user_id is None:
            return 0

        data = await self.atoll.notifications_list(limit=50)
        items = list(data.get("notifications") or [])

        if self.store.get_state("notifications_seeded") != "1":
            for item in items:
                nid = int(item["id"])
                cat = str(item.get("created_at") or "")
                self.store.record_notified(nid, cat, None)
            self.store.set_state("notifications_seeded", "1")
            log.info("Seeded %d existing Atoll notification(s) without sending DMs", len(items))
            return 0

        unseen = [
            item
            for item in items
            if not self.store.is_notified(int(item["id"]), str(item.get("created_at") or ""))
        ]
        # Deliver oldest first
        unseen.reverse()
        sent = 0
        for item in unseen:
            nid = int(item["id"])
            cat = str(item.get("created_at") or "")
            text, target_url = format_notification_dm(item)
            dm_resp = await self.telegram.send_message(self.config.owner_telegram_user_id, text)
            dm_msg_id = int(dm_resp["message_id"]) if dm_resp.get("message_id") else None
            self.store.record_notified(nid, cat, dm_msg_id)
            if target_url and dm_msg_id is not None:
                actor = item.get("actor") or {}
                self.store.record_dm_reply_target(
                    tg_dm_msg_id=dm_msg_id,
                    target_atoll_url=target_url,
                    actor_domain=str(actor.get("domain") or "") or None,
                    kind=str(item.get("kind") or ""),
                )
            sent += 1
        return sent

    async def _telegram_loop(self) -> None:
        while not self._stop_event.is_set():
            raw_last = self.store.get_state("last_update_id")
            offset = int(raw_last) + 1 if raw_last is not None else None
            try:
                updates = await self.telegram.get_updates(
                    offset=offset,
                    timeout=25,
                    allowed_updates=["channel_post", "edited_channel_post", "message"],
                )
                for upd in updates:
                    await self.process_update(upd)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Telegram polling error: %s", exc)
                await asyncio.sleep(3.0)

    async def _notification_loop(self) -> None:
        if self.config.owner_telegram_user_id is None or self.config.notify_poll_seconds <= 0:
            return
        while not self._stop_event.is_set():
            try:
                sent = await self.poll_notifications_once()
                if sent:
                    log.info("Delivered %d Atoll notification DM(s)", sent)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Atoll notification polling error: %s", exc)

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=float(self.config.notify_poll_seconds)
                )

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, self.request_stop)

        log.info(
            "Starting tg-atoll-bridge for channel @%s -> %s",
            self.config.telegram_channel_username,
            self.config.atoll_base_url,
        )
        tg_task = asyncio.create_task(self._telegram_loop())
        notify_task = asyncio.create_task(self._notification_loop())
        stop_wait = asyncio.create_task(self._stop_event.wait())

        try:
            await stop_wait
        finally:
            tg_task.cancel()
            notify_task.cancel()
            await asyncio.gather(tg_task, notify_task, return_exceptions=True)
            await self.flush_all_albums()
            log.info("Bridge stopped cleanly")
