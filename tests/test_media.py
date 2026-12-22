import io
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from tg_atoll_bridge.config import Config
from tg_atoll_bridge.media import ffmpeg_available, process_media, should_download_media
from tg_atoll_bridge.models import CanonicalMedia


def _make_config(tmp_path: Path, **overrides: object) -> Config:
    base = dict(
        atoll_base_url="https://atoll.example.com",
        atoll_token="tok",
        telegram_bot_token=None,
        telegram_channel_username="my_channel",
        telegram_channel_id=None,
        owner_telegram_user_id=None,
        public_mirror_base_url="https://notes.example.com",
        data_dir=tmp_path,
        max_image_dim=800,
        image_webp_quality=80,
        max_video_mb=0.01,
        max_audio_mb=2.0,
    )
    base.update(overrides)
    return Config(**base)  # type: ignore[arg-type]


def _make_jpeg(width: int, height: int) -> bytes:
    img = Image.new("RGB", (width, height), color=(120, 180, 220))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def test_photo_resized_and_encoded_to_webp(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, max_image_dim=800)
    raw = _make_jpeg(2000, 1000)
    item = CanonicalMedia(kind="photo", filename="big.jpg", mime_type="image/jpeg", alt="sample")

    pm, note = process_media(item, raw, config=cfg, fallback_url="https://notes.example.com/posts/1")
    assert note is None
    assert pm is not None
    assert pm.mime_type == "image/webp"
    assert pm.filename == "big.webp"
    assert pm.alt == "sample"
    with Image.open(io.BytesIO(pm.data)) as out:
        assert out.size == (800, 400)


def test_photo_exif_orientation_transpose(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, max_image_dim=1600)
    img = Image.new("RGB", (400, 200), color=(255, 0, 0))
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 CW -> 200x400
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)

    item = CanonicalMedia(kind="photo", filename="rot.jpg", mime_type="image/jpeg")
    pm, note = process_media(item, buf.getvalue(), config=cfg, fallback_url="https://t.me/my_channel/1")
    assert note is None and pm is not None
    with Image.open(io.BytesIO(pm.data)) as out:
        assert out.size == (200, 400)


@pytest.mark.skipif(not ffmpeg_available(), reason="ffmpeg not installed")
def test_ogg_voice_transcoded_to_mp3(tmp_path: Path) -> None:
    ogg_path = tmp_path / "voice.oga"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.4",
            "-c:a",
            "libvorbis",
            "-f",
            "ogg",
            str(ogg_path),
        ],
        check=True,
    )
    raw = ogg_path.read_bytes()
    assert raw.startswith(b"OggS")

    cfg = _make_config(tmp_path)
    item = CanonicalMedia(kind="voice", filename="voice.oga", mime_type="audio/ogg")
    pm, note = process_media(item, raw, config=cfg, fallback_url="https://notes.example.com/posts/2")
    assert note is None
    assert pm is not None
    assert pm.mime_type == "audio/mpeg"
    assert pm.filename == "voice.mp3"
    assert not pm.data.startswith(b"OggS")
    assert pm.data.startswith(b"ID3") or (pm.data[0] == 0xFF and (pm.data[1] & 0xE0) == 0xE0)


def test_oversized_video_falls_back_to_thumb_and_link(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, max_video_mb=0.001)  # ~1 KB limit
    thumb = _make_jpeg(320, 180)
    item = CanonicalMedia(kind="video", filename="clip.mp4", mime_type="video/mp4", file_size=2_000_000)

    pm, note = process_media(
        item,
        b"0" * 2048,
        config=cfg,
        thumb_bytes=thumb,
        fallback_url="https://notes.example.com/posts/99",
    )
    assert pm is not None
    assert pm.mime_type == "image/webp"
    assert pm.filename == "clip_thumb.webp"
    assert note == "[View full video](https://notes.example.com/posts/99)"


def test_tgs_sticker_and_pdf_document_fallback(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    sticker = CanonicalMedia(kind="sticker", filename="s.tgs", mime_type="application/x-tgsticker", alt="🎉")
    pm, note = process_media(sticker, b"raw", config=cfg, fallback_url="https://t.me/my_channel/3")
    assert pm is None
    assert note == "🎉"

    doc = CanonicalMedia(kind="document", filename="report.pdf", mime_type="application/pdf")
    pm2, note2 = process_media(doc, b"%PDF-1.7", config=cfg, fallback_url="https://notes.example.com/posts/4")
    assert pm2 is None
    assert note2 == "[Attachment (report.pdf)](https://notes.example.com/posts/4)"


def test_should_download_media_policy(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, max_video_mb=5.0, max_audio_mb=5.0, sync_stickers=False)
    mb = 1024 * 1024

    # Non-image documents are never downloaded
    assert not should_download_media(
        CanonicalMedia(kind="document", filename="report.pdf", mime_type="application/pdf", file_size=100_000),
        cfg,
    )
    assert not should_download_media(
        CanonicalMedia(kind="document", filename="archive.zip", mime_type="application/zip", file_size=100_000),
        cfg,
    )

    # Image documents larger than max_video_mb (but <= 20 MB Bot API cap) still download for WebP compression
    assert should_download_media(
        CanonicalMedia(kind="document", filename="scan.png", mime_type="image/png", file_size=8 * mb),
        cfg,
    )
    assert not should_download_media(
        CanonicalMedia(kind="document", filename="huge.png", mime_type="image/png", file_size=21 * mb),
        cfg,
    )

    # Photos & voice/audio allow up to 20 MB (voice shrinks during 96k MP3 transcode)
    assert should_download_media(
        CanonicalMedia(kind="photo", filename="p.jpg", mime_type="image/jpeg", file_size=12 * mb),
        cfg,
    )
    assert not should_download_media(
        CanonicalMedia(kind="photo", filename="p.jpg", mime_type="image/jpeg", file_size=21 * mb),
        cfg,
    )
    assert should_download_media(
        CanonicalMedia(kind="voice", filename="v.oga", mime_type="audio/ogg", file_size=8 * mb),
        cfg,
    )
    assert should_download_media(
        CanonicalMedia(kind="audio", filename="a.wav", mime_type="audio/wav", file_size=15 * mb),
        cfg,
    )

    # Videos/animations/video_notes respect max_video_bytes
    for vkind in ("video", "animation", "video_note"):
        assert should_download_media(
            CanonicalMedia(kind=vkind, filename="c.mp4", mime_type="video/mp4", file_size=4 * mb),  # type: ignore[arg-type]
            cfg,
        )
        assert not should_download_media(
            CanonicalMedia(kind=vkind, filename="c.mp4", mime_type="video/mp4", file_size=6 * mb),  # type: ignore[arg-type]
            cfg,
        )

    # Stickers: .tgs always False; static follows sync_stickers
    assert not should_download_media(
        CanonicalMedia(kind="sticker", filename="s.tgs", mime_type="application/x-tgsticker", file_size=50_000),
        cfg,
    )
    assert not should_download_media(
        CanonicalMedia(kind="sticker", filename="s.webp", mime_type="image/webp", file_size=50_000),
        cfg,
    )
    cfg_stickers = _make_config(tmp_path, sync_stickers=True)
    assert should_download_media(
        CanonicalMedia(kind="sticker", filename="s.webp", mime_type="image/webp", file_size=50_000),
        cfg_stickers,
    )
    assert not should_download_media(
        CanonicalMedia(kind="sticker", filename="s.tgs", mime_type="application/x-tgsticker", file_size=50_000),
        cfg_stickers,
    )

