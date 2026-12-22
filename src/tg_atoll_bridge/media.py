from __future__ import annotations

import io
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

from tg_atoll_bridge.config import Config
from tg_atoll_bridge.models import CanonicalMedia, PreparedMedia

log = logging.getLogger(__name__)

_IMAGE_MIME_PREFIXES = ("image/",)
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif", ".avif"}
BOT_API_MAX_FILE_BYTES = 20 * 1024 * 1024


def should_download_media(item: CanonicalMedia, config: Config) -> bool:
    """Return whether a Telegram media item should be fetched before processing."""
    kind = item.kind
    size = item.file_size
    if kind == "unsupported":
        return False
    if kind == "sticker":
        suffix = Path(item.filename).suffix.lower()
        if suffix == ".tgs" or item.mime_type == "application/x-tgsticker":
            return False
        if not config.sync_stickers:
            return False
        return size is None or size <= BOT_API_MAX_FILE_BYTES
    if kind == "document":
        if not _is_image_document(item, None):
            return False
        return size is None or size <= BOT_API_MAX_FILE_BYTES
    if kind in {"photo", "voice", "audio"}:
        return size is None or size <= BOT_API_MAX_FILE_BYTES
    if kind in {"video", "animation", "video_note"}:
        limit = min(config.max_video_bytes, BOT_API_MAX_FILE_BYTES)
        return size is None or size <= limit
    return False


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _sniff_media_mime(data: bytes) -> str | None:
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if data.startswith(b"OggS"):
        return "application/ogg"
    if data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return "audio/wave"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _stem_or_default(filename: str, fallback: str) -> str:
    if not filename:
        return fallback
    stem = Path(filename).stem
    return stem or fallback


def _encode_image_to_webp(
    raw_bytes: bytes,
    *,
    max_dim: int,
    quality: int,
    stem: str,
    alt: str,
    keep_gif_max_bytes: int | None = None,
) -> PreparedMedia:
    with Image.open(io.BytesIO(raw_bytes)) as img:
        is_animated_gif = getattr(img, "format", "") == "GIF" and getattr(img, "is_animated", False)
        if is_animated_gif and keep_gif_max_bytes is not None and len(raw_bytes) <= keep_gif_max_bytes:
            return PreparedMedia(
                data=raw_bytes,
                filename=f"{stem}.gif",
                mime_type="image/gif",
                alt=alt,
            )

        transposed = ImageOps.exif_transpose(img)
        if transposed.mode not in {"RGB", "RGBA"}:
            has_alpha = transposed.mode in {"LA", "PA"} or (
                transposed.mode == "P" and "transparency" in transposed.info
            )
            transposed = transposed.convert("RGBA" if has_alpha else "RGB")

        width, height = transposed.size
        longest = max(width, height)
        if longest > max_dim > 0:
            scale = max_dim / float(longest)
            new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
            transposed = transposed.resize(new_size, Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        transposed.save(buf, format="WEBP", quality=quality, method=4)
        return PreparedMedia(
            data=buf.getvalue(),
            filename=f"{stem}.webp",
            mime_type="image/webp",
            alt=alt,
        )


def _transcode_audio_to_mp3(raw_bytes: bytes, input_suffix: str) -> bytes:
    if not ffmpeg_available():
        raise RuntimeError("ffmpeg is required to transcode audio/voice messages to MP3")
    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = Path(tmpdir) / f"input{input_suffix or '.bin'}"
        out_path = Path(tmpdir) / "output.mp3"
        in_path.write_bytes(raw_bytes)
        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(in_path),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "96k",
            "-f",
            "mp3",
            str(out_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed ({result.returncode}): {result.stderr.strip()}")
        return out_path.read_bytes()


def _transcode_video_to_mp4(raw_bytes: bytes, input_suffix: str) -> bytes:
    if not ffmpeg_available():
        raise RuntimeError("ffmpeg is required to transcode video to MP4")
    with tempfile.TemporaryDirectory() as tmpdir:
        in_path = Path(tmpdir) / f"input{input_suffix or '.bin'}"
        out_path = Path(tmpdir) / "output.mp4"
        in_path.write_bytes(raw_bytes)
        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(in_path),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "28",
            "-movflags",
            "+faststart",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-f",
            "mp4",
            str(out_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed ({result.returncode}): {result.stderr.strip()}")
        return out_path.read_bytes()


def _maybe_thumb_webp(
    thumb_bytes: bytes | None,
    *,
    config: Config,
    alt: str,
    stem: str,
) -> PreparedMedia | None:
    if not thumb_bytes:
        return None
    try:
        return _encode_image_to_webp(
            thumb_bytes,
            max_dim=config.max_image_dim,
            quality=config.image_webp_quality,
            stem=f"{stem}_thumb",
            alt=alt,
        )
    except Exception as exc:
        log.warning("Failed to encode thumbnail for %s: %s", stem, exc)
        return None


def _is_image_document(item: CanonicalMedia, raw_bytes: bytes | None) -> bool:
    if item.mime_type.lower().startswith(_IMAGE_MIME_PREFIXES):
        return True
    if Path(item.filename).suffix.lower() in _IMAGE_EXTENSIONS:
        return True
    if raw_bytes:
        sniffed = _sniff_media_mime(raw_bytes)
        if sniffed and sniffed.startswith("image/"):
            return True
    return False


def process_media(
    item: CanonicalMedia,
    raw_bytes: bytes | None,
    *,
    config: Config,
    thumb_bytes: bytes | None = None,
    fallback_url: str,
) -> tuple[PreparedMedia | None, str | None]:
    """Normalize a Telegram media item into an Atoll-compatible upload.

    Returns ``(prepared_media, fallback_markdown_note)``.
    """
    kind = item.kind
    stem = _stem_or_default(item.filename, kind)

    if kind == "unsupported":
        label = f"Attachment ({item.filename})" if item.filename else "Media attachment"
        return None, f"[{label}]({fallback_url})"

    if kind == "sticker":
        suffix = Path(item.filename).suffix.lower()
        if suffix == ".tgs" or item.mime_type == "application/x-tgsticker":
            return None, (item.alt or None)
        if not config.sync_stickers:
            return None, None
        if raw_bytes is None:
            return None, None
        sniffed = _sniff_media_mime(raw_bytes)
        if sniffed == "video/webm":
            if len(raw_bytes) <= config.max_video_bytes:
                return PreparedMedia(
                    data=raw_bytes, filename=f"{stem}.webm", mime_type="video/webm", alt=item.alt
                ), None
            return None, None
        try:
            return (
                _encode_image_to_webp(
                    raw_bytes,
                    max_dim=512,
                    quality=config.image_webp_quality,
                    stem=stem,
                    alt=item.alt,
                ),
                None,
            )
        except Exception as exc:
            log.warning("Skipping unreadable sticker %s: %s", item.filename, exc)
            return None, None

    if kind == "photo" or (kind == "document" and _is_image_document(item, raw_bytes)):
        if raw_bytes is None:
            return None, f"[View image]({fallback_url})"
        try:
            return (
                _encode_image_to_webp(
                    raw_bytes,
                    max_dim=config.max_image_dim,
                    quality=config.image_webp_quality,
                    stem=stem,
                    alt=item.alt,
                    keep_gif_max_bytes=config.max_video_bytes,
                ),
                None,
            )
        except Exception as exc:
            log.warning("Failed to process image %s: %s", item.filename, exc)
            label = f"Image ({item.filename})" if item.filename else "View image"
            return None, f"[{label}]({fallback_url})"

    if kind in {"voice", "audio"}:
        if raw_bytes is None:
            label = f"Audio ({item.filename})" if item.filename else "Listen to audio"
            return None, f"[{label}]({fallback_url})"

        sniffed = _sniff_media_mime(raw_bytes)
        # Go's http.DetectContentType returns application/ogg for OggS headers,
        # which Atoll rejects (it only allows audio/ogg). Always transcode non-MP3
        # audio and all voice messages to MP3.
        if kind == "audio" and sniffed == "audio/mpeg":
            out_bytes = raw_bytes
        else:
            suffix = Path(item.filename).suffix.lower() or (".oga" if kind == "voice" else ".audio")
            try:
                out_bytes = _transcode_audio_to_mp3(raw_bytes, suffix)
            except Exception as exc:
                log.warning("Failed to transcode audio %s: %s", item.filename, exc)
                label = f"Audio ({item.filename})" if item.filename else "Listen to audio"
                return None, f"[{label}]({fallback_url})"

        if len(out_bytes) > config.max_audio_bytes:
            label = f"Audio ({item.filename})" if item.filename else "Listen to audio"
            return None, f"[{label}]({fallback_url})"

        return (
            PreparedMedia(
                data=out_bytes,
                filename=f"{stem}.mp3",
                mime_type="audio/mpeg",
                alt=item.alt,
            ),
            None,
        )

    if kind in {"video", "animation", "video_note"}:
        note = f"[View full video]({fallback_url})"
        if item.file_size is not None and item.file_size > config.max_video_bytes:
            thumb = _maybe_thumb_webp(thumb_bytes, config=config, alt=item.alt, stem=stem)
            return thumb, note
        if raw_bytes is None:
            thumb = _maybe_thumb_webp(thumb_bytes, config=config, alt=item.alt, stem=stem)
            return thumb, note
        if len(raw_bytes) > config.max_video_bytes:
            thumb = _maybe_thumb_webp(thumb_bytes, config=config, alt=item.alt, stem=stem)
            return thumb, note

        sniffed = _sniff_media_mime(raw_bytes)
        if sniffed == "video/mp4":
            return (
                PreparedMedia(
                    data=raw_bytes, filename=f"{stem}.mp4", mime_type="video/mp4", alt=item.alt
                ),
                None,
            )
        if sniffed == "video/webm":
            return (
                PreparedMedia(
                    data=raw_bytes, filename=f"{stem}.webm", mime_type="video/webm", alt=item.alt
                ),
                None,
            )

        suffix = Path(item.filename).suffix.lower() or ".mp4"
        try:
            mp4 = _transcode_video_to_mp4(raw_bytes, suffix)
            if len(mp4) <= config.max_video_bytes:
                return (
                    PreparedMedia(
                        data=mp4, filename=f"{stem}.mp4", mime_type="video/mp4", alt=item.alt
                    ),
                    None,
                )
        except Exception as exc:
            log.warning("Failed to transcode video %s: %s", item.filename, exc)

        thumb = _maybe_thumb_webp(thumb_bytes, config=config, alt=item.alt, stem=stem)
        return thumb, note

    # Non-media document (PDF, ZIP, etc.)
    label = f"Attachment ({item.filename})" if item.filename else "Attachment"
    return None, f"[{label}]({fallback_url})"
