from __future__ import annotations

from typing import Any, Protocol

from tg_atoll_bridge.models import CanonicalMedia
from tg_atoll_bridge.store import DmReplyTarget, SyncedPostRecord


class AtollGateway(Protocol):
    async def profile_get(self) -> dict[str, Any]: ...

    async def upload_media(
        self,
        data: bytes,
        filename: str,
        mime_type: str,
        alt: str = "",
    ) -> dict[str, Any]: ...

    async def post_create(
        self,
        content: str,
        *,
        media: list[str] | None = None,
        refs: list[dict[str, str]] | None = None,
        published_at: str | None = None,
        audience: str | None = None,
    ) -> dict[str, Any]: ...

    async def post_update(
        self,
        url: str,
        *,
        content: str | None = None,
        media: list[str] | None = None,
        quotes: list[str] | None = None,
    ) -> dict[str, Any]: ...

    async def post_list(
        self,
        *,
        only: str = "",
        before: str = "",
        limit: int = 100,
    ) -> dict[str, Any]: ...

    async def notifications_list(
        self,
        *,
        before: str = "",
        limit: int = 50,
    ) -> dict[str, Any]: ...


class TelegramGateway(Protocol):
    async def get_me(self) -> dict[str, Any]: ...

    async def get_updates(
        self,
        offset: int | None = None,
        *,
        timeout: int = 30,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]: ...

    async def get_file(self, file_id: str) -> dict[str, Any]: ...

    async def download_file(self, file_path: str) -> bytes: ...

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]: ...


class StateRepository(Protocol):
    def get_synced(self, tg_msg_id: int) -> SyncedPostRecord | None: ...

    def lookup_atoll_url(self, tg_msg_id: int) -> str | None: ...

    def get_album_msg_ids(self, atoll_url: str) -> list[int]: ...

    def record_synced_post(
        self,
        *,
        msg_ids: list[int],
        media_group_id: str | None,
        atoll_url: str,
        content_hash: str,
        media_ids: list[str],
        source: str,
        published_at: str,
        media_fingerprint: str = "",
        synced_at: int | None = None,
    ) -> None: ...

    def get_state(self, key: str) -> str | None: ...

    def set_state(self, key: str, value: str) -> None: ...

    def is_notified(self, notification_id: int, created_at: str) -> bool: ...

    def record_notified(
        self, notification_id: int, created_at: str, tg_dm_msg_id: int | None = None
    ) -> None: ...

    def record_dm_reply_target(
        self,
        *,
        tg_dm_msg_id: int,
        target_atoll_url: str,
        actor_domain: str | None,
        kind: str,
        created_at: int | None = None,
    ) -> None: ...

    def lookup_dm_reply_target(self, tg_dm_msg_id: int) -> DmReplyTarget | None: ...

    def stats(self) -> dict[str, object]: ...


class MediaLoader(Protocol):
    async def load(self, item: CanonicalMedia) -> tuple[bytes | None, bytes | None]: ...

    async def aclose(self) -> None: ...
