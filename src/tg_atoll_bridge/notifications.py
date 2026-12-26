from __future__ import annotations

import logging
import re
from typing import Any

from tg_atoll_bridge.ports import AtollGateway, StateRepository, TelegramGateway

log = logging.getLogger(__name__)

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(https?://[^)]+\)")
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


def _excerpt(raw: object, max_len: int, *, single_line: bool = False) -> str:
    text = _MD_LINK_RE.sub(r"\1", str(raw or ""))
    text = re.sub(r"\s+", " ", text).strip() if single_line else text.strip()
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def _format_reactor(reactor: dict[str, Any]) -> str:
    person = reactor.get("person") if isinstance(reactor.get("person"), dict) else reactor
    domain = str(person.get("domain") or "").strip()
    name = str(person.get("name") or "").strip()
    emoji = str(reactor.get("emoji") or "").strip()
    who = f"@{domain}" if domain else (name or "?")
    label = f"{emoji} {who}" if emoji else who
    if reactor.get("private"):
        label = f"{label} (private)"
    return label


def format_notification_dm(notification: dict[str, Any]) -> tuple[str, str | None]:
    kind = str(notification.get("kind") or "event")
    header = _KIND_LABELS.get(kind, f"🔔 {kind}")
    actor = _actor_label(notification.get("actor"))

    lines = [f"{header} from {actor}"]

    if kind == "reaction":
        reactors = [r for r in (notification.get("reactors") or []) if isinstance(r, dict)]
        if reactors:
            parts = [_format_reactor(r) for r in reactors[:6]]
            if len(reactors) > 6:
                parts.append(f"+{len(reactors) - 6} more")
            lines.append(", ".join(parts))
        target = notification.get("target")
        if isinstance(target, dict) and target.get("url"):
            excerpt = _excerpt(target.get("content"), 120, single_line=True)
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
            excerpt = _excerpt(post.get("content"), 500)
            if excerpt:
                lines.append("")
                lines.append(excerpt)
            if post.get("url"):
                lines.append("")
                lines.append(str(post["url"]))
        elif notification.get("url"):
            lines.append(str(notification["url"]))

        if kind == "outside_mention":
            target = notification.get("target")
            if isinstance(target, dict) and target.get("url"):
                lines.append(f"On: {target['url']}")

        group = notification.get("group")
        if not isinstance(group, dict) and isinstance(post, dict):
            group = post.get("group")
        if isinstance(group, dict):
            gname = str(group.get("name") or "").strip()
            gurl = str(group.get("url") or "").strip()
            if gname and gurl:
                lines.append(f"Group: {gname} ({gurl})")
            elif gname or gurl:
                lines.append(f"Group: {gname or gurl}")

    target_url = _extract_reply_target_url(notification)
    if target_url:
        lines.append("")
        lines.append("↩️ Reply to this message to reply on Atoll.")

    return "\n".join(lines), target_url


class NotificationRelay:
    """Polls Atoll notifications and delivers unseen events to the owner's Telegram DM."""

    def __init__(
        self,
        *,
        owner_user_id: int | None,
        store: StateRepository,
        atoll: AtollGateway,
        telegram: TelegramGateway,
    ) -> None:
        self.owner_user_id = owner_user_id
        self.store = store
        self.atoll = atoll
        self.telegram = telegram

    async def poll_once(self) -> int:
        if self.owner_user_id is None:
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
        # Deliver oldest first regardless of API ordering
        unseen.sort(key=lambda item: (str(item.get("created_at") or ""), int(item["id"])))
        sent = 0
        for item in unseen:
            nid = int(item["id"])
            cat = str(item.get("created_at") or "")
            text, target_url = format_notification_dm(item)
            dm_resp = await self.telegram.send_message(self.owner_user_id, text)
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
