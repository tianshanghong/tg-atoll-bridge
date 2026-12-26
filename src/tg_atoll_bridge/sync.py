from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from tg_atoll_bridge.config import Config
from tg_atoll_bridge.formatting import (
    content_hash,
    format_blockquote,
    normalize_for_reconcile,
    normalize_plain_for_reconcile,
    rewrite_markdown_urls,
    should_skip_post,
)
from tg_atoll_bridge.media import _is_image_document, process_media, should_download_media
from tg_atoll_bridge.models import CanonicalMedia, CanonicalPost, PreparedMedia
from tg_atoll_bridge.ports import AtollGateway, MediaLoader, StateRepository, TelegramGateway
from tg_atoll_bridge.store import SyncedPostRecord
from tg_atoll_bridge.telegram import TelegramFileTooBigError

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


@dataclass
class ReconcileIndex:
    """Multi-tier index for crash-safe and cross-source reconciliation against Atoll."""

    by_exact: dict[tuple[int, str], str] = field(default_factory=dict)
    by_plain: dict[tuple[int, str], str] = field(default_factory=dict)
    by_timestamp: dict[int, list[str]] = field(default_factory=dict)
    total_posts: int = 0

    def add(self, published_at: str, content: str, url: str) -> None:
        if not url:
            return
        self.total_posts += 1
        sec = _parse_iso_epoch_sec(published_at)
        if sec is None:
            return
        exact = (sec, normalize_for_reconcile(content))
        self.by_exact.setdefault(exact, url)
        plain_text = normalize_plain_for_reconcile(content)
        if plain_text:
            self.by_plain.setdefault((sec, plain_text), url)
        urls = self.by_timestamp.setdefault(sec, [])
        if url not in urls:
            urls.append(url)

    def match(self, published_at: str, content: str) -> str | None:
        sec = _parse_iso_epoch_sec(published_at)
        if sec is None:
            return None
        exact = (sec, normalize_for_reconcile(content))
        if exact in self.by_exact:
            return self.by_exact[exact]
        plain_text = normalize_plain_for_reconcile(content)
        if plain_text:
            plain_hit = self.by_plain.get((sec, plain_text))
            if plain_hit is not None:
                return plain_hit
        same_sec = self.by_timestamp.get(sec)
        if same_sec and len(same_sec) == 1:
            return same_sec[0]
        return None

    def __len__(self) -> int:
        return self.total_posts


class DefaultMediaLoader:
    """Fetches media bytes from local files, Telegram Bot API, or remote URLs."""

    def __init__(
        self,
        config: Config,
        telegram: TelegramGateway | None = None,
        *,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.telegram = telegram
        self._http_transport = http_transport
        self._http_client: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(
                timeout=30.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"},
                transport=self._http_transport,
            )
        return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    async def _fetch_remote(self, url: str) -> bytes | None:
        try:
            resp = await self._client().get(url)
            resp.raise_for_status()
            return resp.content
        except httpx.HTTPError as exc:
            log.warning("Failed fetching remote media %s: %s", url, exc)
            return None

    async def load(self, item: CanonicalMedia) -> tuple[bytes | None, bytes | None]:
        raw: bytes | None = None
        thumb: bytes | None = None

        if item.local_path is not None and item.local_path.is_file():
            raw = item.local_path.read_bytes()
        elif item.telegram_file_id and self.telegram is not None:
            if should_download_media(item, self.config):
                try:
                    info = await self.telegram.get_file(item.telegram_file_id)
                    fp = str(info.get("file_path") or "")
                    if fp:
                        raw = await self.telegram.download_file(fp)
                except TelegramFileTooBigError:
                    log.info(
                        "Telegram file too big for Bot API getFile (%s); using fallback",
                        item.filename,
                    )
                except Exception as exc:
                    log.warning("Failed downloading Telegram media %s: %s", item.filename, exc)
        elif item.remote_url and should_download_media(item, self.config):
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
                log.warning(
                    "Failed downloading Telegram thumbnail for %s: %s", item.filename, exc
                )
        elif item.thumb_remote_url:
            thumb = await self._fetch_remote(item.thumb_remote_url)

        return raw, thumb


class SyncEngine:
    def __init__(
        self,
        config: Config,
        store: StateRepository,
        atoll: AtollGateway,
        telegram: TelegramGateway | None = None,
        *,
        media_loader: MediaLoader | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.atoll = atoll
        self.telegram = telegram
        self._owns_loader = media_loader is None
        self.media_loader: MediaLoader = (
            media_loader
            if media_loader is not None
            else DefaultMediaLoader(config, telegram=telegram, http_transport=http_transport)
        )

    async def aclose(self) -> None:
        if self._owns_loader:
            await self.media_loader.aclose()

    async def reconcile_from_atoll(self) -> ReconcileIndex:
        """Build a lookup index of existing owner posts on Atoll for crash-safe backfill."""
        index = ReconcileIndex()
        before = ""
        while True:
            page = await self.atoll.post_list(before=before, limit=100)
            posts = page.get("posts") or []
            for p in posts:
                url = str(p.get("url") or "")
                pub = str(p.get("published_at") or "")
                content = str(p.get("content") or "")
                index.add(pub, content, url)
            nxt = str(page.get("next") or "")
            if not nxt or not posts:
                break
            before = nxt
        log.info("Loaded %d existing Atoll post(s) into reconciliation index", len(index))
        return index

    def _find_existing(self, post: CanonicalPost) -> SyncedPostRecord | None:
        checked = [post.primary_msg_id, *(m for m in post.msg_ids if m != post.primary_msg_id)]
        for mid in checked:
            rec = self.store.get_synced(mid)
            if rec is not None:
                return rec
        return None

    def _predict_prelim_notes(self, post: CanonicalPost) -> list[str]:
        fallback_url = self.config.fallback_post_url(post.primary_msg_id)
        notes: list[str] = []
        for item in post.media:
            if item.kind == "unsupported":
                label = f"Attachment ({item.filename})" if item.filename else "Media attachment"
                notes.append(f"[{label}]({fallback_url})")
            elif item.kind == "document" and not _is_image_document(item, None):
                label = f"Attachment ({item.filename})" if item.filename else "Attachment"
                notes.append(f"[{label}]({fallback_url})")
            elif item.kind == "sticker":
                suffix = Path(item.filename).suffix.lower()
                if (suffix == ".tgs" or item.mime_type == "application/x-tgsticker") and item.alt:
                    notes.append(item.alt)
            elif (
                item.kind in {"video", "animation", "video_note"}
                and item.file_size is not None
                and item.file_size > self.config.max_video_bytes
            ):
                notes.append(f"[View full video]({fallback_url})")
        if post.has_unsupported_media and not any(
            "Attachment" in n or "video" in n.lower() for n in notes
        ):
            notes.append(f"[View original post]({fallback_url})")
        return notes

    def _resolve_internal_references(
        self,
        post: CanonicalPost,
        reply_url: str | None,
        *,
        self_atoll_url: str | None = None,
    ) -> tuple[dict[str, str], list[str], str | None]:
        url_rewrites: dict[str, str] = {}
        quote_urls: list[str] = []
        self_ids = set(post.msg_ids)
        self_norm = self_atoll_url.rstrip("/") if self_atoll_url else None

        def _add_quote(url: str | None) -> None:
            if not url or url == reply_url or url in quote_urls:
                return
            if self_norm and url.rstrip("/") == self_norm:
                return
            quote_urls.append(url)

        for raw_url, target_id in post.internal_quote_links:
            if target_id in self_ids:
                continue
            mapped = self.store.lookup_atoll_url(target_id)
            if mapped:
                url_rewrites[raw_url] = mapped
                _add_quote(mapped)

        resolved_fwd_url = post.forwarded_from_url
        if post.forwarded_from_msg_id is not None and post.forwarded_from_msg_id not in self_ids:
            mapped_fwd = self.store.lookup_atoll_url(post.forwarded_from_msg_id)
            if mapped_fwd:
                resolved_fwd_url = mapped_fwd
                _add_quote(mapped_fwd)

        # Append external quote_url after internal Atoll post quotes so Atoll
        # renders the cited internal post as the primary full quote card.
        _add_quote(post.quote_url)
        return url_rewrites, quote_urls, resolved_fwd_url

    def _compose_body(
        self,
        post: CanonicalPost,
        fallback_notes: list[str],
        *,
        url_rewrites: dict[str, str] | None = None,
        forwarded_url: str | None = None,
    ) -> str:
        sections: list[str] = []
        if post.forwarded_from:
            if forwarded_url:
                sections.append(f"*Forwarded from [{post.forwarded_from}]({forwarded_url})*")
            else:
                sections.append(f"*Forwarded from {post.forwarded_from}*")
        if post.reply_quote_markdown:
            q_md = rewrite_markdown_urls(post.reply_quote_markdown, url_rewrites or {})
            bq = format_blockquote(q_md)
            if bq:
                sections.append(bq)
        if post.markdown.strip():
            body_md = rewrite_markdown_urls(post.markdown.strip(), url_rewrites or {})
            sections.append(body_md)
        if post.has_unsupported_media and not any(
            "Attachment" in n or "video" in n.lower() for n in fallback_notes
        ):
            fallback_notes = [
                *fallback_notes,
                f"[View original post]({self.config.fallback_post_url(post.primary_msg_id)})",
            ]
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
            raw, thumb = await self.media_loader.load(item)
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

    async def _upload_prepared_media(
        self, prepared_media: list[PreparedMedia]
    ) -> tuple[list[str], int]:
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
        return media_ids, media_bytes

    async def sync_post(
        self,
        post: CanonicalPost,
        *,
        dry_run: bool = False,
        update_existing: bool = False,
        reconciled_index: ReconcileIndex | dict[tuple[int, str], str] | None = None,
        estimate_media: bool = False,
    ) -> SyncResult:
        if should_skip_post(post.raw_hashtags, self.config.skip_hashtags):
            return SyncResult(status="skipped_filtered", msg_ids=post.msg_ids, detail="skip hashtag")

        existing = self._find_existing(post)
        if existing is not None and not update_existing:
            if not dry_run:
                missing_ids = [
                    mid for mid in post.msg_ids if self.store.get_synced(mid) is None
                ]
                if missing_ids:
                    self.store.record_synced_post(
                        msg_ids=missing_ids,
                        media_group_id=existing.media_group_id or post.media_group_id,
                        atoll_url=existing.atoll_url,
                        content_hash=existing.content_hash,
                        media_ids=existing.media_ids,
                        media_fingerprint=existing.media_fingerprint,
                        source=existing.source,
                        published_at=existing.published_at,
                    )
            return SyncResult(
                status="skipped_exists",
                msg_ids=post.msg_ids,
                atoll_url=existing.atoll_url,
            )

        reply_url = self._resolve_reply_url(post)
        url_rewrites, quote_urls, resolved_fwd_url = self._resolve_internal_references(
            post,
            reply_url,
            self_atoll_url=existing.atoll_url if existing is not None else None,
        )
        fingerprints = [m.fingerprint() for m in post.media]
        media_fp = "|".join(fingerprints)

        prelim_notes = self._predict_prelim_notes(post)
        prelim_body = self._compose_body(
            post,
            prelim_notes,
            url_rewrites=url_rewrites,
            forwarded_url=resolved_fwd_url,
        )

        album_msg_ids = (
            self.store.get_album_msg_ids(existing.atoll_url) if existing is not None else []
        )
        is_partial_album_edit = (
            existing is not None
            and update_existing
            and len(album_msg_ids) > 1
            and len(post.msg_ids) == 1
        )
        effective_fp = existing.media_fingerprint if (is_partial_album_edit and existing) else media_fp
        quote_hash_key = "\n".join(quote_urls) or None
        h = content_hash(prelim_body, quote_hash_key, reply_url, [effective_fp] if effective_fp else [])

        if existing is not None and update_existing and existing.content_hash == h:
            return SyncResult(
                status="skipped_unchanged",
                msg_ids=post.msg_ids,
                atoll_url=existing.atoll_url,
            )

        if existing is None and reconciled_index is not None:
            if isinstance(reconciled_index, ReconcileIndex):
                matched_url = reconciled_index.match(post.published_at, prelim_body)
            else:
                key = _reconcile_key(post.published_at, prelim_body)
                matched_url = reconciled_index.get(key) if key is not None else None
            if matched_url is not None:
                if not dry_run:
                    # Leave content_hash and media_fingerprint blank so plain reruns skip
                    # via tg_msg_id while `--update-existing` can still upgrade media/text.
                    self.store.record_synced_post(
                        msg_ids=post.msg_ids,
                        media_group_id=post.media_group_id,
                        atoll_url=matched_url,
                        content_hash="",
                        media_ids=[],
                        media_fingerprint="",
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
                body = self._compose_body(
                    post,
                    fallback_notes,
                    url_rewrites=url_rewrites,
                    forwarded_url=resolved_fwd_url,
                )
            else:
                body = prelim_body
            if not body and media_count == 0 and not quote_urls and not reply_url:
                return SyncResult(status="skipped_empty", msg_ids=post.msg_ids)
            return SyncResult(
                status="dry_run",
                msg_ids=post.msg_ids,
                media_count=media_count,
                media_bytes=media_bytes,
                detail=body[:80],
            )

        if existing is not None and update_existing:
            quotes = quote_urls
            if is_partial_album_edit:
                # Telegram edited_channel_post sends only the edited message of an album.
                # Omit `media` so Atoll preserves all existing album attachments.
                body = prelim_body
                updated = await self.atoll.post_update(
                    existing.atoll_url,
                    content=body,
                    media=None,
                    quotes=quotes,
                )
                atoll_url = str(updated.get("url") or existing.atoll_url)
                self.store.record_synced_post(
                    msg_ids=album_msg_ids,
                    media_group_id=existing.media_group_id or post.media_group_id,
                    atoll_url=atoll_url,
                    content_hash=h,
                    media_ids=existing.media_ids,
                    media_fingerprint=existing.media_fingerprint,
                    source=post.source,
                    published_at=existing.published_at,
                )
                return SyncResult(
                    status="updated",
                    msg_ids=album_msg_ids,
                    atoll_url=atoll_url,
                    media_count=len(existing.media_ids),
                    media_bytes=0,
                )

            if media_fp and existing.media_fingerprint == media_fp and existing.media_ids:
                # Caption-only edit with unchanged media: reuse uploaded media IDs.
                body = prelim_body
                updated = await self.atoll.post_update(
                    existing.atoll_url,
                    content=body,
                    media=existing.media_ids,
                    quotes=quotes,
                )
                atoll_url = str(updated.get("url") or existing.atoll_url)
                self.store.record_synced_post(
                    msg_ids=album_msg_ids or post.msg_ids,
                    media_group_id=post.media_group_id,
                    atoll_url=atoll_url,
                    content_hash=h,
                    media_ids=existing.media_ids,
                    media_fingerprint=media_fp,
                    source=post.source,
                    published_at=post.published_at,
                )
                return SyncResult(
                    status="updated",
                    msg_ids=album_msg_ids or post.msg_ids,
                    atoll_url=atoll_url,
                    media_count=len(existing.media_ids),
                    media_bytes=0,
                )

            prepared_media, fallback_notes = await self.prepare_media_for_post(post)
            body = self._compose_body(
                post,
                fallback_notes,
                url_rewrites=url_rewrites,
                forwarded_url=resolved_fwd_url,
            )
            media_ids, media_bytes = await self._upload_prepared_media(prepared_media)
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
                media_fingerprint=media_fp,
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

        prepared_media, fallback_notes = await self.prepare_media_for_post(post)
        body = self._compose_body(
            post,
            fallback_notes,
            url_rewrites=url_rewrites,
            forwarded_url=resolved_fwd_url,
        )

        if not body and not prepared_media and not quote_urls and not reply_url:
            return SyncResult(status="skipped_empty", msg_ids=post.msg_ids)

        media_ids, media_bytes = await self._upload_prepared_media(prepared_media)

        refs: list[dict[str, str]] = []
        if reply_url:
            refs.append({"rel": "reply", "url": reply_url})
        for q_url in quote_urls:
            refs.append({"rel": "quote", "url": q_url})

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
            media_fingerprint=media_fp,
            source=post.source,
            published_at=post.published_at,
        )
        if reconciled_index is not None:
            if isinstance(reconciled_index, ReconcileIndex):
                reconciled_index.add(post.published_at, prelim_body, atoll_url)
            else:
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
        reply_quote_markdown: str | None = None,
        quote_urls: list[str] | None = None,
    ) -> dict[str, Any]:
        media_ids: list[str] = []
        notes: list[str] = []
        for item in media_items:
            raw, thumb = await self.media_loader.load(item)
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

        parts: list[str] = []
        if reply_quote_markdown:
            bq = format_blockquote(reply_quote_markdown)
            if bq:
                parts.append(bq)
        if markdown.strip():
            parts.append(markdown.strip())
        note_block = "\n".join(notes).strip()
        if note_block:
            parts.append(note_block)
        body = "\n\n".join(parts).strip()
        if not body and not media_ids:
            raise ValueError("Cannot send an empty reply to Atoll")

        refs: list[dict[str, str]] = [{"rel": "reply", "url": target_atoll_url}]
        seen_quotes: set[str] = {target_atoll_url}
        for q_url in quote_urls or ():
            if q_url and q_url not in seen_quotes:
                seen_quotes.add(q_url)
                refs.append({"rel": "quote", "url": q_url})

        # Leave audience unset so Atoll inherits the target post's circle/group.
        return await self.atoll.post_create(
            body,
            media=media_ids or None,
            refs=refs,
        )
