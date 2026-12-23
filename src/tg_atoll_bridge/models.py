from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

MediaKind = Literal[
    "photo",
    "video",
    "animation",
    "video_note",
    "voice",
    "audio",
    "sticker",
    "document",
    "unsupported",
]


@dataclass
class CanonicalMedia:
    kind: MediaKind
    filename: str = ""
    mime_type: str = ""
    file_size: int | None = None
    alt: str = ""
    local_path: Path | None = None
    remote_url: str | None = None
    telegram_file_id: str | None = None
    telegram_file_unique_id: str | None = None
    thumb_telegram_file_id: str | None = None
    thumb_local_path: Path | None = None
    thumb_remote_url: str | None = None

    def fingerprint(self) -> str:
        # Prefer stable Telegram file_unique_id over rotatable file_id so caption
        # edits don't trigger unnecessary media re-uploads.
        stable_tg_id = self.telegram_file_unique_id or self.telegram_file_id or ""
        parts = [
            self.kind,
            self.filename,
            self.mime_type,
            str(self.file_size or ""),
            stable_tg_id,
            self.local_path.name if self.local_path else "",
            self.remote_url or "",
        ]
        return "|".join(parts)


@dataclass
class CanonicalPost:
    msg_ids: list[int]
    primary_msg_id: int
    published_at: str
    markdown: str = ""
    media_group_id: str | None = None
    quote_url: str | None = None
    reply_to_msg_id: int | None = None
    reply_quote_markdown: str | None = None
    internal_quote_links: list[tuple[str, int]] = field(default_factory=list)
    media: list[CanonicalMedia] = field(default_factory=list)
    forwarded_from: str | None = None
    forwarded_from_url: str | None = None
    forwarded_from_msg_id: int | None = None
    has_unsupported_media: bool = False
    raw_hashtags: list[str] = field(default_factory=list)
    source: str = "live"


@dataclass(frozen=True)
class PreparedMedia:
    data: bytes
    filename: str
    mime_type: str
    alt: str = ""
