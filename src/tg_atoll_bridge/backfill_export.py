from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tg_atoll_bridge.formatting import desktop_text_to_markdown
from tg_atoll_bridge.models import CanonicalMedia, CanonicalPost
from tg_atoll_bridge.telegram import merge_album_posts


def _resolve_export_path(base_dir: Path, raw_path: object) -> Path | None:
    if not raw_path or not isinstance(raw_path, str):
        return None
    if raw_path.startswith("("):
        # Telegram Desktop uses strings like "(File not included. Change data exporting settings to download.)"
        return None
    candidate = base_dir / raw_path
    return candidate if candidate.is_file() else None


def _parse_export_timestamp(msg: dict[str, Any]) -> tuple[str, int]:
    raw_unix = msg.get("date_unixtime")
    if raw_unix is not None:
        try:
            sec = int(raw_unix)
            return datetime.fromtimestamp(sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), sec
        except ValueError:
            pass
    raw_date = str(msg.get("date") or "")
    if raw_date:
        try:
            dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), int(dt.timestamp())
        except ValueError:
            pass
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), 0


def _extract_export_media(msg: dict[str, Any], base_dir: Path) -> tuple[list[CanonicalMedia], bool]:
    media: list[CanonicalMedia] = []
    has_unsupported = False

    if msg.get("photo"):
        raw_p = msg["photo"]
        p_path = _resolve_export_path(base_dir, raw_p)
        if p_path is None:
            has_unsupported = True
        else:
            media.append(
                CanonicalMedia(
                    kind="photo",
                    filename=p_path.name,
                    mime_type="image/jpeg",
                    file_size=p_path.stat().st_size,
                    local_path=p_path,
                )
            )

    if msg.get("file"):
        raw_f = msg["file"]
        f_path = _resolve_export_path(base_dir, raw_f)
        media_type = str(msg.get("media_type") or "")
        mime_type = str(msg.get("mime_type") or "")
        thumb_path = _resolve_export_path(base_dir, msg.get("thumbnail"))
        filename = str(msg.get("file_name") or (f_path.name if f_path else Path(str(raw_f)).name))
        if f_path is None:
            if media_type == "sticker" and str(msg.get("sticker_emoji") or ""):
                media.append(
                    CanonicalMedia(
                        kind="sticker",
                        filename=filename,
                        mime_type=mime_type or "application/x-tgsticker",
                        alt=str(msg.get("sticker_emoji") or ""),
                    )
                )
            else:
                has_unsupported = True
                kind_map = {
                    "voice_message": "voice",
                    "audio_file": "audio",
                    "video_file": "video",
                    "animation": "animation",
                    "video_message": "video_note",
                }
                media.append(
                    CanonicalMedia(
                        kind=kind_map.get(media_type, "document"),  # type: ignore[arg-type]
                        filename=filename,
                        mime_type=mime_type,
                        thumb_local_path=thumb_path,
                    )
                )
        else:
            kind_map = {
                "voice_message": "voice",
                "audio_file": "audio",
                "video_file": "video",
                "animation": "animation",
                "video_message": "video_note",
                "sticker": "sticker",
            }
            kind = kind_map.get(media_type, "document")
            media.append(
                CanonicalMedia(
                    kind=kind,  # type: ignore[arg-type]
                    filename=filename,
                    mime_type=mime_type,
                    file_size=f_path.stat().st_size,
                    alt=str(msg.get("sticker_emoji") or msg.get("title") or ""),
                    local_path=f_path,
                    thumb_local_path=thumb_path,
                )
            )

    return media, has_unsupported


def load_export_history(
    export_json_path: Path,
    *,
    min_id: int | None = None,
    max_id: int | None = None,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
) -> list[CanonicalPost]:
    data = json.loads(export_json_path.read_text(encoding="utf-8"))
    messages = data.get("messages") or []
    base_dir = export_json_path.parent

    raw_posts: list[tuple[int, CanonicalPost]] = []
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("type") != "message":
            continue
        if "id" not in msg:
            continue
        msg_id = int(msg["id"])
        published_at, unix_sec = _parse_export_timestamp(msg)
        markdown, quote_url, hashtags = desktop_text_to_markdown(
            msg.get("text"),
            msg.get("text_entities"),
            own_domains=own_domains,
            channel_username=channel_username,
        )
        media, has_unsupported = _extract_export_media(msg, base_dir)
        reply_id = msg.get("reply_to_message_id")
        fwd = msg.get("forwarded_from")
        post = CanonicalPost(
            msg_ids=[msg_id],
            primary_msg_id=msg_id,
            published_at=published_at,
            markdown=markdown,
            quote_url=quote_url,
            reply_to_msg_id=int(reply_id) if reply_id is not None else None,
            media=media,
            forwarded_from=str(fwd) if fwd else None,
            has_unsupported_media=has_unsupported,
            raw_hashtags=hashtags,
            source="backfill_export",
        )
        raw_posts.append((unix_sec, post))

    # Group consecutive album messages exported by Telegram Desktop with the same
    # unix timestamp where continuation entries carry media and empty text.
    grouped: list[CanonicalPost] = []
    current_group: list[CanonicalPost] = []
    current_ts: int | None = None

    for unix_sec, post in sorted(raw_posts, key=lambda pair: pair[1].primary_msg_id):
        if (
            current_group
            and current_ts == unix_sec
            and post.media
            and not post.markdown.strip()
            and current_group[0].media
            and post.reply_to_msg_id == current_group[0].reply_to_msg_id
        ):
            current_group.append(post)
        else:
            if current_group:
                grouped.append(
                    current_group[0] if len(current_group) == 1 else merge_album_posts(current_group)
                )
            current_group = [post]
            current_ts = unix_sec

    if current_group:
        grouped.append(
            current_group[0] if len(current_group) == 1 else merge_album_posts(current_group)
        )

    result: list[CanonicalPost] = []
    for post in grouped:
        if min_id is not None and post.primary_msg_id < min_id:
            continue
        if max_id is not None and post.primary_msg_id > max_id:
            continue
        result.append(post)
    return result
