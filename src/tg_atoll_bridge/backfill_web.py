from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup, Tag

from tg_atoll_bridge.formatting import (
    extract_all_urls_from_web_html,
    extract_channel_post_links,
    web_html_to_markdown,
)
from tg_atoll_bridge.models import CanonicalMedia, CanonicalPost

log = logging.getLogger(__name__)

_BG_URL_RE = re.compile(r"background-image\s*:\s*url\(['\"]?(https?://[^'\")]+)['\"]?\)")
_POST_ID_RE = re.compile(r"/(\d+)$")


def _parse_iso_time(raw: str | None) -> str:
    if not raw:
        return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_reply_id(block: Tag) -> int | None:
    reply_el = block.select_one("a.tgme_widget_message_reply")
    if reply_el is None:
        return None
    href = str(reply_el.get("href") or "")
    path = urlparse(href).path.rstrip("/")
    m = _POST_ID_RE.search(path)
    return int(m.group(1)) if m else None


def _extract_forwarded_from(
    block: Tag, channel_lower: str
) -> tuple[str | None, str | None, int | None]:
    fwd = block.select_one(".tgme_widget_message_forwarded_from_name")
    if fwd is None:
        return None, None, None
    text = fwd.get_text(" ", strip=True) or None
    href = str(fwd.get("href") or "").strip() or None
    fwd_msg_id: int | None = None
    if href:
        parsed = urlparse(href)
        host = (parsed.hostname or "").lower()
        if host in {"t.me", "telegram.me"}:
            parts = parsed.path.strip("/").split("/")
            if parts and parts[0].lower() == "s":
                parts = parts[1:]
            if len(parts) == 2 and parts[0].lower() == channel_lower and parts[1].isdigit():
                fwd_msg_id = int(parts[1])
    return text, href, fwd_msg_id


def _extract_poll_markdown(block: Tag) -> str:
    q_el = block.select_one(".tgme_widget_message_poll_question")
    if q_el is None:
        return ""
    question = q_el.get_text(" ", strip=True)
    if not question:
        return ""
    note = f"**Poll:** {question}"
    opts = [
        el.get_text(" ", strip=True)
        for el in block.select(".tgme_widget_message_poll_option_text")
        if el.get_text(" ", strip=True)
    ]
    if opts:
        note = note + "\n\n" + "\n".join(f"- {o}" for o in opts)
    return note


def _extract_web_media(
    block: Tag, msg_id: int, channel_lower: str
) -> tuple[list[CanonicalMedia], bool, list[int]]:
    media: list[CanonicalMedia] = []
    seen_urls: set[str] = set()
    sibling_ids: list[int] = [msg_id]
    has_unsupported = block.select_one(".message_media_not_supported") is not None

    # Photos (both single and grouped albums)
    for photo_el in block.select("a.tgme_widget_message_photo_wrap"):
        href = str(photo_el.get("href") or "").strip()
        if href:
            parts = urlparse(href).path.strip("/").split("/")
            if len(parts) == 2 and parts[0].lower() == channel_lower and parts[1].isdigit():
                sid = int(parts[1])
                if sid not in sibling_ids:
                    sibling_ids.append(sid)
        style = str(photo_el.get("style") or "")
        m = _BG_URL_RE.search(style)
        if not m:
            continue
        url = m.group(1)
        if url in seen_urls:
            continue
        seen_urls.add(url)
        media.append(
            CanonicalMedia(
                kind="photo",
                filename=f"photo_{msg_id}_{len(media) + 1}.jpg",
                mime_type="image/jpeg",
                remote_url=url,
            )
        )

    # Video poster thumbnails (may exist on <video> wrappers or unsupported large-video placeholders)
    video_thumbs: list[str] = []
    for thumb_el in block.select("i.tgme_widget_message_video_thumb"):
        m = _BG_URL_RE.search(str(thumb_el.get("style") or ""))
        if m and m.group(1) not in video_thumbs:
            video_thumbs.append(m.group(1))

    # Videos & animations
    video_count = 0
    for video_el in block.select("video.tgme_widget_message_video"):
        src = str(video_el.get("src") or "").strip()
        if not src:
            source = video_el.select_one("source")
            src = str(source.get("src") or "").strip() if source else ""
        thumb_url = video_thumbs[video_count] if video_count < len(video_thumbs) else None
        if src and src not in seen_urls:
            seen_urls.add(src)
            video_count += 1
            media.append(
                CanonicalMedia(
                    kind="video",
                    filename=f"video_{msg_id}_{len(media) + 1}.mp4",
                    mime_type="video/mp4",
                    remote_url=src,
                    thumb_remote_url=thumb_url,
                )
            )
        elif not src:
            has_unsupported = True
            if thumb_url:
                video_count += 1
                media.append(
                    CanonicalMedia(
                        kind="video",
                        filename=f"video_{msg_id}_{len(media) + 1}.mp4",
                        mime_type="video/mp4",
                        thumb_remote_url=thumb_url,
                    )
                )

    if video_count == 0 and has_unsupported and video_thumbs:
        for t_url in video_thumbs:
            media.append(
                CanonicalMedia(
                    kind="video",
                    filename=f"video_{msg_id}_{len(media) + 1}.mp4",
                    mime_type="video/mp4",
                    thumb_remote_url=t_url,
                )
            )

    # Voice messages
    for voice_el in block.select("audio.tgme_widget_message_voice"):
        src = str(voice_el.get("src") or "").strip()
        if src and src not in seen_urls:
            seen_urls.add(src)
            media.append(
                CanonicalMedia(
                    kind="voice",
                    filename=f"voice_{msg_id}_{len(media) + 1}.oga",
                    mime_type="audio/ogg",
                    remote_url=src,
                )
            )
        elif not src:
            has_unsupported = True

    # Documents (usually metadata only on t.me/s)
    for doc_el in block.select(".tgme_widget_message_document_wrap"):
        title_el = doc_el.select_one(".tgme_widget_message_document_title")
        filename = title_el.get_text(strip=True) if title_el else ""
        media.append(CanonicalMedia(kind="document", filename=filename))

    return media, has_unsupported, sorted(sibling_ids)


def parse_web_page(
    html: str,
    channel_username: str,
    *,
    own_domains: set[str] | None = None,
    mirror_base_url: str | None = None,
    atoll_base_url: str | None = None,
) -> list[CanonicalPost]:
    soup = BeautifulSoup(html, "html.parser")
    channel_lower = channel_username.strip().lstrip("@").lower()
    posts: list[CanonicalPost] = []

    for block in soup.select(".tgme_widget_message[data-post]"):
        classes = block.get("class") or []
        if "service_message" in classes:
            continue
        data_post = str(block.get("data-post") or "")
        if "/" not in data_post:
            continue
        ch, raw_id = data_post.rsplit("/", 1)
        if ch.lower() != channel_lower or not raw_id.isdigit():
            continue
        msg_id = int(raw_id)

        time_el = block.select_one("time[datetime]")
        published_at = _parse_iso_time(str(time_el.get("datetime")) if time_el else None)

        text_el = block.select_one(".tgme_widget_message_text.js-message_text")
        if text_el is None:
            # Skip reply quote text blocks when there is no standalone message text
            for candidate in block.select(".tgme_widget_message_text"):
                if candidate.find_parent(class_="tgme_widget_message_reply") is None:
                    text_el = candidate
                    break

        preview_urls: list[str] = []
        preview_el = block.select_one("a.tgme_widget_message_link_preview")
        if preview_el is not None and preview_el.get("href"):
            preview_urls.append(str(preview_el.get("href")))

        markdown, quote_url, hashtags = web_html_to_markdown(
            text_el,
            extra_urls=preview_urls,
            own_domains=own_domains,
            channel_username=channel_username,
            atoll_base_url=atoll_base_url,
        )
        poll_md = _extract_poll_markdown(block)
        if poll_md:
            markdown = f"{markdown}\n\n{poll_md}".strip() if markdown else poll_md

        all_urls = extract_all_urls_from_web_html(text_el, extra_urls=preview_urls)
        internal_quote_links = extract_channel_post_links(
            all_urls,
            channel_username=channel_username,
            mirror_base_url=mirror_base_url,
        )

        media, has_unsupported, msg_ids = _extract_web_media(block, msg_id, channel_lower)
        fwd_name, fwd_url, fwd_msg_id = _extract_forwarded_from(block, channel_lower)

        posts.append(
            CanonicalPost(
                msg_ids=msg_ids,
                primary_msg_id=min(msg_ids),
                published_at=published_at,
                markdown=markdown,
                quote_url=quote_url,
                reply_to_msg_id=_extract_reply_id(block),
                internal_quote_links=internal_quote_links,
                media=media,
                forwarded_from=fwd_name,
                forwarded_from_url=fwd_url,
                forwarded_from_msg_id=fwd_msg_id,
                has_unsupported_media=has_unsupported,
                raw_hashtags=hashtags,
                source="backfill_web",
            )
        )

    return posts


async def fetch_channel_history(
    channel_username: str,
    *,
    min_id: int | None = None,
    max_id: int | None = None,
    page_delay: float = 0.2,
    max_pages: int = 200,
    own_domains: set[str] | None = None,
    mirror_base_url: str | None = None,
    atoll_base_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[CanonicalPost]:
    channel = channel_username.strip().lstrip("@")
    url = f"https://t.me/s/{channel}"
    by_id: dict[int, CanonicalPost] = {}
    oldest_seen: int | None = None

    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0"},
        transport=transport,
    ) as client:
        for page_idx in range(max_pages):
            resp = await client.get(url)
            resp.raise_for_status()
            page_posts = parse_web_page(
                resp.text,
                channel,
                own_domains=own_domains,
                mirror_base_url=mirror_base_url,
                atoll_base_url=atoll_base_url,
            )
            if not page_posts:
                break

            page_ids = [p.primary_msg_id for p in page_posts]
            for post in page_posts:
                pid = post.primary_msg_id
                if min_id is not None and pid < min_id:
                    continue
                if max_id is not None and pid > max_id:
                    continue
                by_id[pid] = post

            page_min = min(page_ids)
            if oldest_seen is not None and page_min >= oldest_seen:
                break
            oldest_seen = page_min
            if page_min <= 1 or (min_id is not None and page_min <= min_id):
                break

            url = f"https://t.me/s/{channel}?before={page_min}"
            log.debug("Fetched page %d of %s (oldest id=%d)", page_idx + 1, channel, page_min)
            if page_delay > 0:
                await asyncio.sleep(page_delay)

    return sorted(by_id.values(), key=lambda p: p.primary_msg_id)
