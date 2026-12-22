from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from tg_atoll_bridge.atoll import AtollClient
from tg_atoll_bridge.config import Config
from tg_atoll_bridge.formatting import content_hash, normalize_for_reconcile, should_skip_post
from tg_atoll_bridge.media import process_media
from tg_atoll_bridge.models import CanonicalMedia, CanonicalPost, PreparedMedia
from tg_atoll_bridge.store import Store
from tg_atoll_bridge.telegram import TelegramClient, TelegramFileTooBigError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncResult:
    status: str  # created | updated | skipped_exists | skipped_unchanged | skipped_filtered | skipped_empty | reconciled | dry_run
    msg_ids: list[int]
    atoll_url: str | None = None
    media_count: int = 0
    media_bytes: int = 0
    detail: str = ""


def _parse_iso_epoch_sec(ts: str) -> int | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp())
    except ValueError:
        return None


def _reconcile_key(published_at: str, content: str) -> tuple[int, str] | None:
    sec = _parse_iso_epoch_sec(published_at)
    if sec is None:
        return None
    return (sec, normalize_for_reconcile(content))


class SyncEngine:
    def __init__(
        self,
        config: Config,
        store: Store,
        atoll: AtollClient,
        telegram: TelegramClient | None = None,
        *,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.atoll = atoll
        self.telegram = telegram
        self._http_transport = http_transport

    async def reconcile_from_atoll(self) -> dict[tuple[int, str], str]:
        """Build a lookup index of existing owner posts on Atoll for crash-safe backfill."""
        index: dict[tuple[int, str], str] = {}
        before = ""
        total = 0
        while True:
            page = await self.atoll.post_list(before=before, limit=100)
            posts = page.get("posts") or []
            for p in posts:
                url = str(p.get("url") or "")
                pub = str(p.get("published_at") or "")
                content = str(p.get("content") or "")
                if not url:
                    continue
                total += 1
                key = _reconcile_key(pub, content)
                if key is not None and key not in index:
                    index[key] = url
            nxt = str(page.get("next") or "")
            if not nxt or not posts:
                break
            before = nxt
        log.info("Loaded %d existing Atoll post(s) into reconciliation index", total)
        return index

    async def _fetch_remote(self, url: str) -> bytes | None:
        try:
            async with httpx.AsyncClient(
                timeout=30.0, follow_redirects=True, transport=self._http_transport
            ) as client:
                resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
                resp.raise_for_status()
                return resp.content
        except httpx.HTTPError as exc:
            log.warning("Failed fetching remote media %s: %s", url, exc)
            return None

    async def _load_media_bytes(self, item: CanonicalMedia) -> tuple[bytes | None, bytes | None]:
        raw: bytes | None = None
        thumb: bytes | None = None

        if item.local_path is not None and item.local_path.is_file():
            raw = item.local_path.read_bytes()
        elif item.telegram_file_id and self.telegram is not None:
            if item.file_size is None or item.file_size <= self.config.max_video_bytes or item.kind == "photo":
                try:
                    info = await self.telegram.get_file(item.telegram_file_id)
                    fp = str(info.get("file_path") or "")
                    if fp:
                        raw = await self.telegram.download_file(fp)
                except TelegramFileTooBigError:
                    log.info("Telegram file too big for Bot API getFile (%s); using fallback", item.filename)
                except Exception as exc:
                    log.warning("Failed downloading Telegram media %s: %s", item.filename, exc)
        elif item.remote_url:
            raw = await self._fetch_remote(item.remote_url)

        if item.thumb_local_path is not None and item.thumb_local_path.is_file():
            thumb = item.thumb_local_path.read_bytes()
        elif item.thumb_telegram_file_id and self.telegram is not None:
            try:
                info = await self.telegram.get_file(item.thumb_telegram_file_id)
                fp = str(info.get("file_path") or "")
                if fp:
                    thumb = await self.telegram.download_file(fp)
            except Exception as exc:
                log.warning("Failed downloading Telegram thumbnail for %s: %s", item.filename, exc)
        elif item.thumb_remote_url:
            thumb = await self._fetch_remote(item.thumb_remote_url)

        return raw, thumb

    def _compose_body(
        self,
        post: CanonicalPost,
        fallback_notes: list[str],
    ) -> str:
        sections: list[str] = []
        if post.forwarded_from:
            sections.append(f"*Forwarded from {post.forwarded_from}*")
        if post.markdown.strip():
            sections.append(post.markdown.strip())
        if post.has_unsupported_media and not any("Attachment" in n or "video" in n.lower() for n in fallback_notes):
            fallback_notes = [*fallback_notes, f"[View original post]({self.config.fallback_post_url(post.primary_msg_id)})"]
        dedup_notes: list[str] = []
        for note in fallback_notes:
            if note and note not in dedup_notes:
                dedup_notes.append(note)
        if dedup_notes:
            sections.append("\n".join(dedup_notes))
        return "\n\n".join(sections).strip()

    async def prepare_media_for_post(
        self, post: CanonicalPost
    ) -> tuple[list[PreparedMedia], list[str]]:
        prepared: list[PreparedMedia] = []
        fallback_notes: list[str] = []
        fallback_url = self.config.fallback_post_url(post.primary_msg_id)
        for item in post.media:
            raw, thumb = await self._load_media_bytes(item)
            pm, note = process_media(
                item,
                raw,
                config=self.config,
                thumb_bytes=thumb,
                fallback_url=fallback_url,
            )
            if pm is not None:
                prepared.append(pm)
            if note:
                fallback_notes.append(note)
        return prepared, fallback_notes

    def _resolve_reply_url(self, post: CanonicalPost) -> str | None:
        if post.reply_to_msg_id is None:
            return None
        mapped = self.store.lookup_atoll_url(post.reply_to_msg_id)
        if mapped:
            return mapped
        return self.config.fallback_post_url(post.reply_to_msg_id)

    async def sync_post(
        self,
        post: CanonicalPost,
        *,
        dry_run: bool = False,
        update_existing: bool = False,
        reconciled_index: dict[tuple[int, str], str] | None = None,
        estimate_media: bool = False,
    ) -> SyncResult:
        if should_skip_post(post.raw_hashtags, self.config.skip_hashtags):
            return SyncResult(status="skipped_filtered", msg_ids=post.msg_ids, detail="skip hashtag")

        existing = self.store.get_synced(post.primary_msg_id)
        if existing is not None and not update_existing:
            return SyncResult(
                status="skipped_exists",
                msg_ids=post.msg_ids,
                atoll_url=existing.atoll_url,
            )

        reply_url = self._resolve_reply_url(post)
        fingerprints = [m.fingerprint() for m in post.media]

        # Build preliminary hash & content to check unchanged/reconcile before uploading media
        prelim_notes: list[str] = []
        if post.has_unsupported_media:
            prelim_notes.append(f"[View original post]({self.config.fallback_post_url(post.primary_msg_id)})")
        prelim_body = self._compose_body(post, prelim_notes)
        h = content_hash(prelim_body, post.quote_url, reply_url, fingerprints)

        if existing is not None and update_existing and existing.content_hash == h:
            return SyncResult(
                status="skipped_unchanged",
                msg_ids=post.msg_ids,
                atoll_url=existing.atoll_url,
            )

        if existing is None and reconciled_index is not None:
            key = _reconcile_key(post.published_at, prelim_body)
            if key is not None and key in reconciled_index:
                matched_url = reconciled_index[key]
                if not dry_run:
                    self.store.record_synced_post(
                        msg_ids=post.msg_ids,
                        media_group_id=post.media_group_id,
                        atoll_url=matched_url,
                        content_hash=h,
                        media_ids=[],
                        source=post.source,
                        published_at=post.published_at,
                    )
                return SyncResult(
                    status="reconciled",
                    msg_ids=post.msg_ids,
                    atoll_url=matched_url,
                )

        if dry_run:
            media_bytes = 0
            media_count = len(post.media)
            if estimate_media and post.media:
                prepared, fallback_notes = await self.prepare_media_for_post(post)
                media_count = len(prepared)
                media_bytes = sum(len(pm.data) for pm in prepared)
                body = self._compose_body(post, fallback_notes)
            else:
                body = prelim_body
            if not body and media_count == 0 and not post.quote_url and not reply_url:
                return SyncResult(status="skipped_empty", msg_ids=post.msg_ids)
            return SyncResult(
                status="dry_run",
                msg_ids=post.msg_ids,
                media_count=media_count,
                media_bytes=media_bytes,
                detail=body[:80],
            )

        prepared_media, fallback_notes = await self.prepare_media_for_post(post)
        body = self._compose_body(post, fallback_notes)

        if not body and not prepared_media and not post.quote_url and not reply_url:
            return SyncResult(status="skipped_empty", msg_ids=post.msg_ids)

        media_ids: list[str] = []
        media_bytes = 0
        for pm in prepared_media:
            uploaded = await self.atoll.upload_media(
                pm.data, pm.filename, pm.mime_type, alt=pm.alt
            )
            mid = str(uploaded.get("id") or "")
            if mid:
                media_ids.append(mid)
            media_bytes += len(pm.data)

        if existing is not None and update_existing:
            quotes = [post.quote_url] if post.quote_url else []
            updated = await self.atoll.post_update(
                existing.atoll_url,
                content=body,
                media=media_ids,
                quotes=quotes,
            )
            atoll_url = str(updated.get("url") or existing.atoll_url)
            self.store.record_synced_post(
                msg_ids=post.msg_ids,
                media_group_id=post.media_group_id,
                atoll_url=atoll_url,
                content_hash=h,
                media_ids=media_ids,
                source=post.source,
                published_at=post.published_at,
            )
            return SyncResult(
                status="updated",
                msg_ids=post.msg_ids,
                atoll_url=atoll_url,
                media_count=len(media_ids),
                media_bytes=media_bytes,
            )

        refs: list[dict[str, str]] = []
        if reply_url:
            refs.append({"rel": "reply", "url": reply_url})
        if post.quote_url:
            refs.append({"rel": "quote", "url": post.quote_url})

        created = await self.atoll.post_create(
            body,
            media=media_ids or None,
            refs=refs or None,
            published_at=post.published_at,
            audience="public",
        )
        atoll_url = str(created.get("url") or "")
        if not atoll_url:
            raise RuntimeError(f"Atoll post_create returned no url for msg {post.msg_ids}")

        self.store.record_synced_post(
            msg_ids=post.msg_ids,
            media_group_id=post.media_group_id,
            atoll_url=atoll_url,
            content_hash=h,
            media_ids=media_ids,
            source=post.source,
            published_at=post.published_at,
        )
        if reconciled_index is not None:
            key = _reconcile_key(post.published_at, prelim_body)
            if key is not None:
                reconciled_index[key] = atoll_url

        return SyncResult(
            status="created",
            msg_ids=post.msg_ids,
            atoll_url=atoll_url,
            media_count=len(media_ids),
            media_bytes=media_bytes,
        )

    async def reply_from_owner_dm(
        self,
        *,
        target_atoll_url: str,
        markdown: str,
        media_items: list[CanonicalMedia],
        fallback_url: str,
    ) -> dict[str, Any]:
        media_ids: list[str] = []
        notes: list[str] = []
        for item in media_items:
            raw, thumb = await self._load_media_bytes(item)
            pm, note = process_media(
                item,
                raw,
                config=self.config,
                thumb_bytes=thumb,
                fallback_url=fallback_url,
            )
            if pm is not None:
                uploaded = await self.atoll.upload_media(
                    pm.data, pm.filename, pm.mime_type, alt=pm.alt
                )
                mid = str(uploaded.get("id") or "")
                if mid:
                    media_ids.append(mid)
            if note:
                notes.append(note)

        parts = [p for p in (markdown.strip(), "\n".join(notes).strip()) if p]
        body = "\n\n".join(parts).strip()
        if not body and not media_ids:
            raise ValueError("Cannot send an empty reply to Atoll")

        # Leave audience unset so Atoll inherits the target post's circle/group.
        return await self.atoll.post_create(
            body,
            media=media_ids or None,
            refs=[{"rel": "reply", "url": target_atoll_url}],
        )
