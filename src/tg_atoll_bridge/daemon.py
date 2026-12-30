from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Awaitable, Callable
from typing import Any

from tg_atoll_bridge.album_buffer import AlbumDebouncer
from tg_atoll_bridge.atoll import AtollError
from tg_atoll_bridge.backfill_web import fetch_channel_history
from tg_atoll_bridge.config import Config
from tg_atoll_bridge.dm_router import OwnerDmRouter
from tg_atoll_bridge.models import CanonicalPost
from tg_atoll_bridge.notifications import NotificationRelay, format_notification_dm
from tg_atoll_bridge.ports import AtollGateway, StateRepository, TelegramGateway
from tg_atoll_bridge.sync import SyncEngine
from tg_atoll_bridge.telegram import parse_telegram_message

BackfillFetcher = Callable[..., Awaitable[list[CanonicalPost]]]

log = logging.getLogger(__name__)

__all__ = ["BridgeDaemon", "format_notification_dm"]


_BOILERPLATE_MSG_KEYS = frozenset(
    {
        "message_id",
        "date",
        "chat",
        "sender_chat",
        "author_signature",
        "message_thread_id",
        "edit_date",
        "has_protected_content",
        "is_automatic_forward",
    }
)


def _is_permanent_atoll_error(exc: Exception) -> bool:
    return isinstance(exc, AtollError) and exc.status_code is not None and 400 <= exc.status_code < 500


class BridgeDaemon:
    def __init__(
        self,
        config: Config,
        store: StateRepository,
        atoll: AtollGateway,
        telegram: TelegramGateway,
        sync_engine: SyncEngine,
        *,
        backfill_fetcher: BackfillFetcher | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.atoll = atoll
        self.telegram = telegram
        self.sync_engine = sync_engine
        self._backfill_fetcher: BackfillFetcher = backfill_fetcher or fetch_channel_history
        self._albums = AlbumDebouncer(
            config.album_debounce_seconds,
            on_flush=self._on_album_flushed,
        )
        self._notifications = NotificationRelay(
            owner_user_id=config.owner_telegram_user_id,
            store=store,
            atoll=atoll,
            telegram=telegram,
        )
        self._dm_router = OwnerDmRouter(
            config=config,
            store=store,
            telegram=telegram,
            sync_engine=sync_engine,
        )
        self._stop_event = asyncio.Event()
        # Updates already accepted (synced or buffered in an album) whose update_id has not
        # yet been committed to the persisted watermark. Telegram keeps redelivering them
        # while the polling offset stays behind, so we must not re-process/re-buffer them.
        self._handled_update_ids: set[int] = set()
        # Update IDs that still block the persisted watermark (buffered/failed albums).
        self._unsafe_update_ids: set[int] = set()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _matches_channel(self, msg: dict[str, Any]) -> bool:
        chat = msg.get("chat") or {}
        if self.config.telegram_channel_id is not None:
            return int(chat.get("id", 0)) == self.config.telegram_channel_id
        username = str(chat.get("username") or "").lstrip("@").lower()
        return username == self.config.telegram_channel_username.lower()

    def _advance_watermark(self, update_id: int) -> None:
        if any(uid <= update_id for uid in self._unsafe_update_ids):
            return
        raw_last = self.store.get_state("last_update_id")
        current = int(raw_last) if raw_last is not None else None
        new_value = current
        if current is None or update_id > current:
            self.store.set_state("last_update_id", str(update_id))
            new_value = update_id
        if new_value is not None:
            self._handled_update_ids = {
                uid for uid in self._handled_update_ids if uid > new_value
            }

    def _clear_album_updates(self, update_ids: list[int]) -> None:
        self._unsafe_update_ids.difference_update(update_ids)
        # Keep handled IDs until the watermark actually passes them; otherwise a later
        # unacknowledged redelivery would re-buffer the already-synced album.

    async def _on_album_flushed(self, merged: CanonicalPost, update_ids: list[int]) -> None:
        try:
            res = await self.sync_engine.sync_post(merged)
            log.info(
                "Album %s (%s) -> %s %s",
                merged.media_group_id,
                merged.msg_ids,
                res.status,
                res.atoll_url or "",
            )
            self._clear_album_updates(update_ids)
            self._advance_watermark(max(update_ids))
        except Exception as exc:
            if _is_permanent_atoll_error(exc):
                log.error(
                    "Permanent Atoll error syncing album %s (%s): %s",
                    merged.media_group_id,
                    merged.msg_ids,
                    exc,
                )
                self._clear_album_updates(update_ids)
                self._advance_watermark(max(update_ids))
            else:
                # Keep the update IDs unsafe and allow Telegram redelivery to retry them.
                self._handled_update_ids.difference_update(update_ids)
                log.exception(
                    "Transient error syncing album %s (%s); holding watermark",
                    merged.media_group_id,
                    merged.msg_ids,
                )

    async def flush_all_albums(self) -> None:
        await self._albums.flush_all()

    async def _handle_channel_post(self, msg: dict[str, Any], update_id: int) -> bool:
        if not self._matches_channel(msg):
            log.debug("Ignoring channel_post from unrelated chat %s", msg.get("chat"))
            return True
        post = parse_telegram_message(msg, self.config, source="live")
        if post.media_group_id:
            self._albums.add(post, update_id=update_id)
            self._unsafe_update_ids.add(update_id)
            return False

        res = await self.sync_engine.sync_post(post)
        if res.status == "skipped_empty":
            extra_keys = sorted(k for k in msg if k not in _BOILERPLATE_MSG_KEYS)
            log.info(
                "Channel post %d -> %s (keys=%s)",
                post.primary_msg_id,
                res.status,
                extra_keys,
            )
        else:
            log.info("Channel post %d -> %s %s", post.primary_msg_id, res.status, res.atoll_url or "")
        return True

    async def _handle_edited_channel_post(self, msg: dict[str, Any]) -> bool:
        if not self._matches_channel(msg):
            return True
        post = parse_telegram_message(msg, self.config, source="live_edit")
        if self.store.get_synced(post.primary_msg_id) is None:
            log.debug("Skipping edit for unsynced message %d", post.primary_msg_id)
            return True
        res = await self.sync_engine.sync_post(post, update_existing=True)
        log.info("Edited post %d -> %s %s", post.primary_msg_id, res.status, res.atoll_url or "")
        return True

    async def process_update(self, update: dict[str, Any]) -> bool:
        """Process one Telegram update. Returns False on transient failure so polling retries."""
        update_id = int(update["update_id"])
        if update_id in self._handled_update_ids:
            # Already processed/buffered before the watermark could advance; redelivery is safe.
            self._advance_watermark(update_id)
            return True
        advance = True
        succeeded = True
        try:
            if isinstance(update.get("channel_post"), dict):
                advance = await self._handle_channel_post(update["channel_post"], update_id)
            elif isinstance(update.get("edited_channel_post"), dict):
                await self._handle_edited_channel_post(update["edited_channel_post"])
            elif isinstance(update.get("message"), dict):
                msg = update["message"]
                if (msg.get("chat") or {}).get("type") == "private":
                    await self._dm_router.handle_message(msg)
        except Exception as exc:
            if _is_permanent_atoll_error(exc):
                log.error("Permanent Atoll error on update %d (advancing watermark): %s", update_id, exc)
                advance = True
            else:
                log.exception("Transient error on update %d (holding watermark for retry)", update_id)
                advance = False
                succeeded = False

        if succeeded:
            self._handled_update_ids.add(update_id)
            if advance:
                self._advance_watermark(update_id)
        return succeeded

    async def poll_notifications_once(self) -> int:
        return await self._notifications.poll_once()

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
                progressed = False
                for upd in updates:
                    if int(upd["update_id"]) not in self._handled_update_ids:
                        progressed = True
                    ok = await self.process_update(upd)
                    if not ok:
                        await asyncio.sleep(3.0)
                        break
                if updates and not progressed:
                    # Telegram redelivers unacknowledged updates (e.g. while an album is
                    # pending and the watermark is held); avoid a tight polling spin.
                    await asyncio.sleep(0.2)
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

    async def run_startup_backfill(self) -> bool:
        """Run opt-in idempotent history backfill before starting live polling.

        Returns True when live polling may start (either completed or skipped),
        and False when interrupted by a graceful stop request.
        """
        mode = self.config.auto_backfill_on_start
        if mode == "false":
            return True
        if self.store.get_state("initial_backfill_done") is not None:
            log.info(
                "Skipping startup backfill (already completed: %s)",
                self.store.get_state("initial_backfill_done"),
            )
            return True

        log.info(
            "Starting idempotent startup backfill (mode=%s, min_id=%s, limit=%s)",
            mode,
            self.config.auto_backfill_min_id,
            self.config.auto_backfill_limit,
        )
        reconciled_index = await self.sync_engine.reconcile_from_atoll()
        if self._stop_event.is_set():
            return False

        posts = await self._backfill_fetcher(
            channel_username=self.config.telegram_channel_username,
            min_id=self.config.auto_backfill_min_id,
            own_domains=self.config.own_domains,
            mirror_base_url=self.config.public_mirror_base_url,
            atoll_base_url=self.config.atoll_base_url,
            page_delay=0.2,
        )
        if self.config.auto_backfill_limit is not None and self.config.auto_backfill_limit >= 0:
            limit = self.config.auto_backfill_limit
            posts = posts[-limit:] if limit > 0 else []

        for idx, post in enumerate(posts, start=1):
            if self._stop_event.is_set():
                log.info("Startup backfill interrupted at %d/%d; will resume on next start", idx - 1, len(posts))
                return False
            try:
                res = await self.sync_engine.sync_post(post, reconciled_index=reconciled_index)
                log.info(
                    "Startup backfill [%d/%d] msg=%s -> %s %s",
                    idx,
                    len(posts),
                    post.msg_ids,
                    res.status,
                    res.atoll_url or "",
                )
            except Exception as exc:
                if _is_permanent_atoll_error(exc):
                    log.error(
                        "Permanent Atoll error during startup backfill msg=%s (skipping): %s",
                        post.msg_ids,
                        exc,
                    )
                    continue
                log.exception(
                    "Transient error during startup backfill msg=%s; leaving marker unset",
                    post.msg_ids,
                )
                raise

            if (
                self.config.auto_backfill_delay > 0
                and res.status in {"created", "updated"}
                and idx < len(posts)
            ):
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._stop_event.wait(), timeout=self.config.auto_backfill_delay
                    )
                if self._stop_event.is_set():
                    log.info("Startup backfill interrupted during delay; will resume on next start")
                    return False

        self.store.set_state("initial_backfill_done", mode)
        log.info("Startup backfill complete (%d post(s) inspected)", len(posts))
        return True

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
        try:
            completed = await self.run_startup_backfill()
            if not completed or self._stop_event.is_set():
                return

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
        finally:
            await self.sync_engine.aclose()
            log.info("Bridge stopped cleanly")
