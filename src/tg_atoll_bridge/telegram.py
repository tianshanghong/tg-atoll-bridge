from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from tg_atoll_bridge.config import Config
from tg_atoll_bridge.formatting import (
    entities_to_markdown,
    extract_all_urls_from_entities,
    extract_channel_post_links,
    extract_quote_url,
)
from tg_atoll_bridge.models import CanonicalMedia, CanonicalPost
from tg_atoll_bridge.rich_message import rich_message_to_markdown

log = logging.getLogger(__name__)

_MAX_ATOLL_MEDIA = 20
_BOT_TOKEN_PATH_RE = re.compile(r"(?i)(/bot)\d+:[A-Za-z0-9_-]+")


def redact_bot_token(text: str) -> str:
    return _BOT_TOKEN_PATH_RE.sub(r"\1<REDACTED>", text)


class TelegramError(RuntimeError):
    def __init__(self, message: str, error_code: int | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code


class TelegramFileTooBigError(TelegramError):
    """Raised when Telegram Bot API refuses getFile because the file exceeds 20 MB."""


class TelegramClient:
    def __init__(
        self,
        bot_token: str,
        *,
        api_base: str = "https://api.telegram.org",
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.bot_token = bot_token
        self.api_base = api_base.rstrip("/")
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> TelegramClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def _call(self, method: str, json_body: dict[str, Any] | None = None) -> Any:
        url = f"{self.api_base}/bot{self.bot_token}/{method}"
        try:
            resp = await self._client.post(url, json=json_body or {})
        except httpx.HTTPError as exc:
            detail = redact_bot_token(str(exc)).strip()
            msg = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
            raise TelegramError(f"Telegram API {method} failed: {msg}") from exc

        try:
            payload = resp.json()
        except ValueError as exc:
            raise TelegramError(
                f"Telegram API {method} returned non-JSON HTTP {resp.status_code}"
            ) from exc

        if not payload.get("ok"):
            desc = str(payload.get("description") or "unknown error")
            code = payload.get("error_code")
            if "file is too big" in desc.lower():
                raise TelegramFileTooBigError(desc, error_code=code)
            raise TelegramError(f"Telegram API {method} error ({code}): {desc}", error_code=code)
        return payload.get("result")

    async def get_me(self) -> dict[str, Any]:
        res = await self._call("getMe")
        return dict(res) if isinstance(res, dict) else {}

    async def get_updates(
        self,
        offset: int | None = None,
        *,
        timeout: int = 30,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        body: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            body["offset"] = offset
        if allowed_updates is not None:
            body["allowed_updates"] = allowed_updates
        res = await self._call("getUpdates", body)
        return list(res) if isinstance(res, list) else []

    async def get_file(self, file_id: str) -> dict[str, Any]:
        res = await self._call("getFile", {"file_id": file_id})
        return dict(res) if isinstance(res, dict) else {}

    async def download_file(self, file_path: str) -> bytes:
        url = f"{self.api_base}/file/bot{self.bot_token}/{file_path.lstrip('/')}"
        try:
            resp = await self._client.get(url)
            resp.raise_for_status()
            return resp.content
        except httpx.HTTPError as exc:
            detail = redact_bot_token(str(exc)).strip()
            msg = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
            raise TelegramError(
                f"Failed downloading Telegram file {file_path}: {msg}"
            ) from exc

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:4096],
            "link_preview_options": {"is_disabled": disable_web_page_preview},
        }
        if reply_to_message_id is not None:
            body["reply_parameters"] = {"message_id": reply_to_message_id}
        res = await self._call("sendMessage", body)
        return dict(res) if isinstance(res, dict) else {}


def _format_forward_origin(
    msg: dict[str, Any], channel_username: str
) -> tuple[str | None, str | None, int | None]:
    ch_lower = channel_username.strip().lstrip("@").lower()
    origin = msg.get("forward_origin")
    if isinstance(origin, dict):
        otype = origin.get("type")
        if otype == "channel":
            chat = origin.get("chat") or {}
            title = str(chat.get("title") or chat.get("username") or "") or None
            username = str(chat.get("username") or "").strip().lstrip("@")
            raw_mid = origin.get("message_id")
            fwd_url = f"https://t.me/{username}/{int(raw_mid)}" if username and raw_mid else None
            self_mid = (
                int(raw_mid) if username and raw_mid and username.lower() == ch_lower else None
            )
            return title, fwd_url, self_mid
        if otype == "user":
            user = origin.get("sender_user") or {}
            name = " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p)
            return (name or user.get("username") or None), None, None
        if otype == "hidden_user":
            return (str(origin.get("sender_user_name") or "") or None), None, None
        if otype == "chat":
            chat = origin.get("sender_chat") or {}
            return (str(chat.get("title") or "") or None), None, None

    fwd_chat = msg.get("forward_from_chat")
    if isinstance(fwd_chat, dict):
        title = str(fwd_chat.get("title") or fwd_chat.get("username") or "") or None
        username = str(fwd_chat.get("username") or "").strip().lstrip("@")
        raw_mid = msg.get("forward_from_message_id")
        fwd_url = f"https://t.me/{username}/{int(raw_mid)}" if username and raw_mid else None
        self_mid = (
            int(raw_mid) if username and raw_mid and username.lower() == ch_lower else None
        )
        return title, fwd_url, self_mid
    fwd_name = msg.get("forward_sender_name")
    if fwd_name:
        return str(fwd_name), None, None
    return None, None, None


def _format_location_markdown(
    lat: object,
    lon: object,
    *,
    title: str | None = None,
    address: str | None = None,
) -> str:
    map_url = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=16/{lat}/{lon}"
    lines: list[str] = []
    if title:
        lines.append(f"**Location:** {title}")
    if address:
        lines.append(address)
    coord_line = f"Location: `{lat}, {lon}` ([Map]({map_url}))"
    lines.append(coord_line)
    return "\n".join(lines)


def _pick_largest_thumb(obj: dict[str, Any]) -> str | None:
    thumb = obj.get("thumbnail") or obj.get("thumb")
    if isinstance(thumb, dict) and thumb.get("file_id"):
        return str(thumb["file_id"])
    return None


def _extract_media(msg: dict[str, Any]) -> list[CanonicalMedia]:
    media: list[CanonicalMedia] = []

    photos = msg.get("photo")
    if isinstance(photos, list) and photos:
        best = max(
            photos,
            key=lambda p: (int(p.get("width", 0)) * int(p.get("height", 0)), int(p.get("file_size", 0))),
        )
        media.append(
            CanonicalMedia(
                kind="photo",
                filename=f"photo_{msg.get('message_id', 0)}.jpg",
                mime_type="image/jpeg",
                file_size=best.get("file_size"),
                telegram_file_id=str(best["file_id"]),
                telegram_file_unique_id=str(best["file_unique_id"]) if best.get("file_unique_id") else None,
            )
        )

    if isinstance(msg.get("video"), dict):
        v = msg["video"]
        media.append(
            CanonicalMedia(
                kind="video",
                filename=str(v.get("file_name") or f"video_{msg.get('message_id', 0)}.mp4"),
                mime_type=str(v.get("mime_type") or "video/mp4"),
                file_size=v.get("file_size"),
                telegram_file_id=str(v["file_id"]),
                telegram_file_unique_id=str(v["file_unique_id"]) if v.get("file_unique_id") else None,
                thumb_telegram_file_id=_pick_largest_thumb(v),
            )
        )

    if isinstance(msg.get("animation"), dict):
        a = msg["animation"]
        media.append(
            CanonicalMedia(
                kind="animation",
                filename=str(a.get("file_name") or f"animation_{msg.get('message_id', 0)}.mp4"),
                mime_type=str(a.get("mime_type") or "video/mp4"),
                file_size=a.get("file_size"),
                telegram_file_id=str(a["file_id"]),
                telegram_file_unique_id=str(a["file_unique_id"]) if a.get("file_unique_id") else None,
                thumb_telegram_file_id=_pick_largest_thumb(a),
            )
        )

    if isinstance(msg.get("video_note"), dict):
        vn = msg["video_note"]
        media.append(
            CanonicalMedia(
                kind="video_note",
                filename=f"video_note_{msg.get('message_id', 0)}.mp4",
                mime_type="video/mp4",
                file_size=vn.get("file_size"),
                telegram_file_id=str(vn["file_id"]),
                telegram_file_unique_id=str(vn["file_unique_id"]) if vn.get("file_unique_id") else None,
                thumb_telegram_file_id=_pick_largest_thumb(vn),
            )
        )

    if isinstance(msg.get("voice"), dict):
        vo = msg["voice"]
        media.append(
            CanonicalMedia(
                kind="voice",
                filename=f"voice_{msg.get('message_id', 0)}.oga",
                mime_type=str(vo.get("mime_type") or "audio/ogg"),
                file_size=vo.get("file_size"),
                telegram_file_id=str(vo["file_id"]),
                telegram_file_unique_id=str(vo["file_unique_id"]) if vo.get("file_unique_id") else None,
            )
        )

    if isinstance(msg.get("audio"), dict):
        au = msg["audio"]
        performer = str(au.get("performer") or "").strip()
        title = str(au.get("title") or "").strip()
        alt = f"{performer} - {title}" if (performer and title) else (title or performer)
        media.append(
            CanonicalMedia(
                kind="audio",
                filename=str(au.get("file_name") or f"audio_{msg.get('message_id', 0)}.mp3"),
                mime_type=str(au.get("mime_type") or "audio/mpeg"),
                file_size=au.get("file_size"),
                alt=alt,
                telegram_file_id=str(au["file_id"]),
                telegram_file_unique_id=str(au["file_unique_id"]) if au.get("file_unique_id") else None,
            )
        )

    if isinstance(msg.get("sticker"), dict):
        st = msg["sticker"]
        is_animated = bool(st.get("is_animated"))
        is_video = bool(st.get("is_video"))
        ext = ".tgs" if is_animated else (".webm" if is_video else ".webp")
        mime = (
            "application/x-tgsticker"
            if is_animated
            else ("video/webm" if is_video else "image/webp")
        )
        media.append(
            CanonicalMedia(
                kind="sticker",
                filename=f"sticker_{msg.get('message_id', 0)}{ext}",
                mime_type=mime,
                file_size=st.get("file_size"),
                alt=str(st.get("emoji") or ""),
                telegram_file_id=str(st["file_id"]),
                telegram_file_unique_id=str(st["file_unique_id"]) if st.get("file_unique_id") else None,
            )
        )

    if isinstance(msg.get("document"), dict) and not isinstance(msg.get("animation"), dict):
        doc = msg["document"]
        media.append(
            CanonicalMedia(
                kind="document",
                filename=str(doc.get("file_name") or f"document_{msg.get('message_id', 0)}"),
                mime_type=str(doc.get("mime_type") or "application/octet-stream"),
                file_size=doc.get("file_size"),
                telegram_file_id=str(doc["file_id"]),
                telegram_file_unique_id=str(doc["file_unique_id"]) if doc.get("file_unique_id") else None,
                thumb_telegram_file_id=_pick_largest_thumb(doc),
            )
        )

    return media


def _parse_checklist(
    checklist: dict[str, Any],
    config: Config,
) -> tuple[str, list[str], list[str]]:
    title_md, _, title_tags = entities_to_markdown(
        str(checklist.get("title") or ""),
        checklist.get("title_entities") or [],
        skip_quote=True,
        own_domains=config.own_domains,
        channel_username=config.telegram_channel_username,
        atoll_base_url=config.atoll_base_url,
    )
    all_urls = extract_all_urls_from_entities(
        str(checklist.get("title") or ""),
        checklist.get("title_entities") or [],
    )
    hashtags = list(title_tags)

    task_lines: list[str] = []
    for task in checklist.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        t_text = str(task.get("text") or "")
        t_ents = task.get("text_entities") or []
        t_md, _, t_tags = entities_to_markdown(
            t_text,
            t_ents,
            skip_quote=True,
            own_domains=config.own_domains,
            channel_username=config.telegram_channel_username,
            atoll_base_url=config.atoll_base_url,
        )
        all_urls.extend(extract_all_urls_from_entities(t_text, t_ents))
        for tag in t_tags:
            if tag not in hashtags:
                hashtags.append(tag)
        if t_md:
            box = "[x]" if task.get("completion_date") else "[ ]"
            task_lines.append(f"- {box} {t_md}")

    sections: list[str] = []
    if title_md:
        sections.append(title_md)
    if task_lines:
        sections.append("\n".join(task_lines))
    return "\n\n".join(sections).strip(), all_urls, hashtags


def parse_telegram_message(msg: dict[str, Any], config: Config, *, source: str = "live") -> CanonicalPost:
    msg_id = int(msg["message_id"])
    ts = int(msg.get("date") or 0)
    published_at = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    if msg.get("text") is not None:
        raw_text = str(msg.get("text") or "")
        entities = msg.get("entities") or []
    else:
        raw_text = str(msg.get("caption") or "")
        entities = msg.get("caption_entities") or []

    link_opts = msg.get("link_preview_options") or {}
    skip_quote = bool(link_opts.get("is_disabled"))
    extra_urls: list[str] = []
    preview_url = str(link_opts.get("url") or "").strip()
    if preview_url and not skip_quote:
        extra_urls.append(preview_url)

    reply_msg = msg.get("reply_to_message")
    reply_to_id = (
        int(reply_msg["message_id"])
        if isinstance(reply_msg, dict) and reply_msg.get("message_id")
        else None
    )
    if reply_to_id is None and isinstance(msg.get("external_reply"), dict):
        ext = msg["external_reply"]
        origin = ext.get("origin") if isinstance(ext.get("origin"), dict) else {}
        ext_chat = ext.get("chat") or origin.get("chat") or {}
        ext_user = str(ext_chat.get("username") or "").strip().lstrip("@")
        ext_mid = ext.get("message_id") or origin.get("message_id")
        if ext_user and ext_mid:
            if ext_user.lower() == config.telegram_channel_username.strip().lstrip("@").lower():
                reply_to_id = int(ext_mid)
            elif not skip_quote:
                extra_urls.append(f"https://t.me/{ext_user}/{int(ext_mid)}")

    rich_media: list[CanonicalMedia] = []
    rich_msg = msg.get("rich_message")
    if isinstance(rich_msg, dict) and rich_msg.get("blocks"):
        markdown, quote_url, hashtags, all_urls, rich_media = rich_message_to_markdown(
            rich_msg,
            msg_id=msg_id,
            extra_urls=extra_urls,
            skip_quote=skip_quote,
            own_domains=config.own_domains,
            channel_username=config.telegram_channel_username,
            atoll_base_url=config.atoll_base_url,
            location_formatter=_format_location_markdown,
            media_extractor=_extract_media,
        )
    else:
        markdown, quote_url, hashtags = entities_to_markdown(
            raw_text,
            entities,
            extra_urls=extra_urls,
            skip_quote=skip_quote,
            own_domains=config.own_domains,
            channel_username=config.telegram_channel_username,
            atoll_base_url=config.atoll_base_url,
        )
        all_urls = extract_all_urls_from_entities(raw_text, entities, extra_urls=extra_urls)

        if isinstance(msg.get("checklist"), dict):
            cl_md, cl_urls, cl_tags = _parse_checklist(msg["checklist"], config)
            if cl_md:
                markdown = f"{markdown}\n\n{cl_md}".strip() if markdown else cl_md
            all_urls.extend(cl_urls)
            for tag in cl_tags:
                if tag not in hashtags:
                    hashtags.append(tag)
            if not skip_quote and quote_url is None:
                quote_url = extract_quote_url(
                    all_urls,
                    own_domains=config.own_domains,
                    channel_username=config.telegram_channel_username,
                    atoll_base_url=config.atoll_base_url,
                )

    internal_quote_links = extract_channel_post_links(
        all_urls,
        channel_username=config.telegram_channel_username,
        mirror_base_url=config.public_mirror_base_url,
    )

    reply_quote_markdown: str | None = None
    quote_obj = msg.get("quote")
    if isinstance(quote_obj, dict) and str(quote_obj.get("text") or "").strip():
        q_md, _, _ = entities_to_markdown(
            str(quote_obj.get("text") or ""),
            quote_obj.get("entities") or [],
            skip_quote=True,
            own_domains=config.own_domains,
            channel_username=config.telegram_channel_username,
        )
        if q_md.strip():
            reply_quote_markdown = q_md.strip()

    # Fallback notes for poll / venue / location / contact
    if isinstance(msg.get("poll"), dict):
        poll = msg["poll"]
        poll_q = str(poll.get("question") or "").strip()
        if poll_q:
            note = f"**Poll:** {poll_q}"
            opts = [
                str(opt.get("text") or "").strip()
                for opt in (poll.get("options") or [])
                if isinstance(opt, dict) and str(opt.get("text") or "").strip()
            ]
            if opts:
                note = note + "\n\n" + "\n".join(f"- {o}" for o in opts)
            markdown = f"{markdown}\n\n{note}".strip() if markdown else note
    elif isinstance(msg.get("venue"), dict):
        venue = msg["venue"]
        loc = venue.get("location") or {}
        lat, lon = loc.get("latitude"), loc.get("longitude")
        if lat is not None and lon is not None:
            note = _format_location_markdown(
                lat,
                lon,
                title=str(venue.get("title") or "").strip() or None,
                address=str(venue.get("address") or "").strip() or None,
            )
            markdown = f"{markdown}\n\n{note}".strip() if markdown else note
    elif isinstance(msg.get("location"), dict):
        loc = msg["location"]
        lat, lon = loc.get("latitude"), loc.get("longitude")
        if lat is not None and lon is not None:
            note = _format_location_markdown(lat, lon)
            markdown = f"{markdown}\n\n{note}".strip() if markdown else note
    elif isinstance(msg.get("contact"), dict) and not markdown:
        contact = msg["contact"]
        name = " ".join(
            p for p in (str(contact.get("first_name") or "").strip(), str(contact.get("last_name") or "").strip()) if p
        )
        if name:
            markdown = f"**Contact:** {name}"

    fwd_name, fwd_url, fwd_msg_id = _format_forward_origin(msg, config.telegram_channel_username)

    media = [*rich_media, *_extract_media(msg)]
    return CanonicalPost(
        msg_ids=[msg_id],
        primary_msg_id=msg_id,
        media_group_id=str(msg["media_group_id"]) if msg.get("media_group_id") else None,
        published_at=published_at,
        markdown=markdown,
        quote_url=quote_url,
        reply_to_msg_id=reply_to_id,
        reply_quote_markdown=reply_quote_markdown,
        internal_quote_links=internal_quote_links,
        media=media,
        forwarded_from=fwd_name,
        forwarded_from_url=fwd_url,
        forwarded_from_msg_id=fwd_msg_id,
        raw_hashtags=hashtags,
        source=source,
    )


def merge_album_posts(posts: list[CanonicalPost]) -> CanonicalPost:
    if not posts:
        raise ValueError("Cannot merge empty album list")
    ordered = sorted(posts, key=lambda p: p.primary_msg_id)
    first = ordered[0]

    msg_ids: list[int] = []
    media: list[CanonicalMedia] = []
    hashtags: list[str] = []
    internal_links: list[tuple[str, int]] = []
    seen_internal: set[str] = set()
    markdown = ""
    quote_url = None
    reply_to_msg_id = None
    reply_quote_markdown = None
    forwarded_from = None
    forwarded_from_url = None
    forwarded_from_msg_id = None
    has_unsupported = False

    for post in ordered:
        for mid in post.msg_ids:
            if mid not in msg_ids:
                msg_ids.append(mid)
        if not markdown and post.markdown:
            markdown = post.markdown
        if quote_url is None and post.quote_url:
            quote_url = post.quote_url
        if reply_to_msg_id is None and post.reply_to_msg_id is not None:
            reply_to_msg_id = post.reply_to_msg_id
        if reply_quote_markdown is None and post.reply_quote_markdown:
            reply_quote_markdown = post.reply_quote_markdown
        if forwarded_from is None and post.forwarded_from:
            forwarded_from = post.forwarded_from
        if forwarded_from_url is None and post.forwarded_from_url:
            forwarded_from_url = post.forwarded_from_url
        if forwarded_from_msg_id is None and post.forwarded_from_msg_id is not None:
            forwarded_from_msg_id = post.forwarded_from_msg_id
        for link in post.internal_quote_links:
            if link[0] not in seen_internal:
                seen_internal.add(link[0])
                internal_links.append(link)
        for tag in post.raw_hashtags:
            if tag not in hashtags:
                hashtags.append(tag)
        has_unsupported = has_unsupported or post.has_unsupported_media
        media.extend(post.media)

    return CanonicalPost(
        msg_ids=sorted(msg_ids),
        primary_msg_id=min(msg_ids),
        media_group_id=first.media_group_id,
        published_at=first.published_at,
        markdown=markdown,
        quote_url=quote_url,
        reply_to_msg_id=reply_to_msg_id,
        reply_quote_markdown=reply_quote_markdown,
        internal_quote_links=internal_links,
        media=media[:_MAX_ATOLL_MEDIA],
        forwarded_from=forwarded_from,
        forwarded_from_url=forwarded_from_url,
        forwarded_from_msg_id=forwarded_from_msg_id,
        has_unsupported_media=has_unsupported,
        raw_hashtags=hashtags,
        source=first.source,
    )
