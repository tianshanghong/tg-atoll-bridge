from __future__ import annotations

import functools
import io
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image


def jpeg_bytes(
    size: tuple[int, int] = (120, 80),
    color: tuple[int, int, int] = (200, 50, 50),
    *,
    exif_orientation: int | None = None,
) -> bytes:
    img = Image.new("RGB", size, color=color)
    buf = io.BytesIO()
    kwargs: dict[str, Any] = {"format": "JPEG", "quality": 90}
    if exif_orientation is not None:
        exif = Image.Exif()
        exif[274] = exif_orientation
        kwargs["exif"] = exif
    img.save(buf, **kwargs)
    return buf.getvalue()


def png_bytes(size: tuple[int, int] = (40, 30), color: tuple[int, int, int] = (10, 200, 10)) -> bytes:
    img = Image.new("RGB", size, color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def webp_bytes(size: tuple[int, int] = (32, 32), color: tuple[int, int, int] = (30, 30, 200)) -> bytes:
    img = Image.new("RGB", size, color=color)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=90)
    return buf.getvalue()


def animated_gif_bytes() -> bytes:
    frames = []
    for color in ((220, 30, 30), (30, 30, 220)):
        frame = Image.new("RGB", (40, 30), color=color).convert("P", palette=Image.Palette.ADAPTIVE)
        frames.append(frame)
    buf = io.BytesIO()
    frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
        optimize=False,
    )
    return buf.getvalue()


def _ffmpeg(args: list[str]) -> bytes:
    result = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", *args],
        capture_output=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode(errors="replace"))
    return result.stdout


@functools.cache
def ogg_opus_bytes() -> bytes:
    return _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.4",
            "-c:a",
            "libopus",
            "-f",
            "ogg",
            "pipe:1",
        ]
    )


@functools.cache
def ogg_vorbis_bytes() -> bytes:
    return _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=0.4",
            "-c:a",
            "libvorbis",
            "-f",
            "ogg",
            "pipe:1",
        ]
    )


@functools.cache
def wav_bytes() -> bytes:
    return _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:duration=0.3",
            "-c:a",
            "pcm_s16le",
            "-f",
            "wav",
            "pipe:1",
        ]
    )


@functools.cache
def mp3_bytes() -> bytes:
    return _ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=550:duration=0.3",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "64k",
            "-f",
            "mp3",
            "pipe:1",
        ]
    )


@functools.cache
def mp4_bytes() -> bytes:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "out.mp4"
        _ffmpeg(
            [
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=64x48:d=0.2:r=10",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "ultrafast",
                "-crf",
                "35",
                "-movflags",
                "+faststart",
                "-an",
                "-f",
                "mp4",
                str(out),
            ]
        )
        return out.read_bytes()


@functools.cache
def webm_bytes() -> bytes:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "out.webm"
        _ffmpeg(
            [
                "-f",
                "lavfi",
                "-i",
                "color=c=green:s=64x48:d=0.2:r=10",
                "-c:v",
                "libvpx",
                "-b:v",
                "20k",
                "-an",
                "-f",
                "webm",
                str(out),
            ]
        )
        return out.read_bytes()


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def entity_for(
    text: str,
    substring: str,
    etype: str,
    *,
    occurrence: int = 0,
    **extra: Any,
) -> dict[str, Any]:
    start = -1
    pos = 0
    for _ in range(occurrence + 1):
        start = text.find(substring, pos)
        if start < 0:
            raise ValueError(f"{substring!r} not found in {text!r}")
        pos = start + 1
    offset = utf16_len(text[:start])
    length = utf16_len(substring)
    entity: dict[str, Any] = {"type": etype, "offset": offset, "length": length}
    entity.update(extra)
    return entity
