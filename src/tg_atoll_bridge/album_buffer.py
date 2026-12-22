from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from tg_atoll_bridge.models import CanonicalPost
from tg_atoll_bridge.telegram import merge_album_posts

AlbumFlushCallback = Callable[[CanonicalPost, list[int]], Awaitable[None]]


class AlbumDebouncer:
    """Groups Telegram media_group_id posts with a sliding debounce timer."""

    def __init__(self, debounce_seconds: float, on_flush: AlbumFlushCallback) -> None:
        self._debounce_seconds = debounce_seconds
        self._on_flush = on_flush
        self._entries: dict[str, list[tuple[int, CanonicalPost]]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def add(self, post: CanonicalPost, *, update_id: int) -> None:
        if not post.media_group_id:
            raise ValueError("AlbumDebouncer requires post.media_group_id")
        gid = post.media_group_id
        self._entries.setdefault(gid, []).append((update_id, post))
        prev = self._tasks.pop(gid, None)
        if prev is not None:
            prev.cancel()
        self._tasks[gid] = asyncio.create_task(self._debounced_flush(gid))

    def min_pending_update_id(self) -> int | None:
        pending: list[int] = []
        for items in self._entries.values():
            for uid, _ in items:
                pending.append(uid)
        return min(pending) if pending else None

    async def _debounced_flush(self, group_id: str) -> None:
        await asyncio.sleep(self._debounce_seconds)
        await self.flush_group(group_id)

    async def flush_group(self, group_id: str) -> None:
        items = self._entries.pop(group_id, [])
        self._tasks.pop(group_id, None)
        if not items:
            return
        update_ids = sorted(uid for uid, _ in items)
        merged = merge_album_posts([post for _, post in items])
        await self._on_flush(merged, update_ids)

    async def flush_all(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        self._tasks.clear()
        for gid in list(self._entries.keys()):
            await self.flush_group(gid)
