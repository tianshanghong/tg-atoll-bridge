from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image

from tests.e2e import fixtures as fx
from tests.e2e.harness import E2EHarness


def _build_export(tmp_path: Path) -> tuple[Path, dict]:
    export_dir = tmp_path / "export-full"
    export_dir.mkdir()

    (export_dir / "photo1.jpg").write_bytes(fx.jpeg_bytes((120, 80), (200, 50, 50)))
    (export_dir / "photo2.jpg").write_bytes(fx.jpeg_bytes((100, 100), (50, 50, 200)))
    (export_dir / "rot.jpg").write_bytes(fx.jpeg_bytes((400, 200), exif_orientation=6))
    (export_dir / "anim.gif").write_bytes(fx.animated_gif_bytes())
    (export_dir / "scan.png").write_bytes(fx.png_bytes())
    (export_dir / "paper.pdf").write_bytes(b"%PDF-1.4 fake pdf")
    (export_dir / "voice.ogg").write_bytes(fx.ogg_opus_bytes())
    (export_dir / "audio.wav").write_bytes(fx.wav_bytes())
    (export_dir / "audio.mp3").write_bytes(fx.mp3_bytes())
    (export_dir / "small.mp4").write_bytes(fx.mp4_bytes())
    big = fx.mp4_bytes() + b"\0" * 60_000
    (export_dir / "big.mp4").write_bytes(big)
    (export_dir / "thumb.jpg").write_bytes(fx.jpeg_bytes((80, 60), (10, 10, 10)))
    (export_dir / "sticker.webp").write_bytes(fx.webp_bytes())

    text2 = "你好 😀 bold italic 代码 link #keep"
    entities2 = [
        {"type": "plain", "text": "你好 😀 "},
        {"type": "bold", "text": "bold"},
        {"type": "plain", "text": " "},
        {"type": "italic", "text": "italic"},
        {"type": "plain", "text": " "},
        {"type": "code", "text": "代码"},
        {"type": "plain", "text": " "},
        {"type": "text_link", "text": "link", "href": "https://ext.example/a"},
        {"type": "plain", "text": " #keep"},
    ]
    text3 = "Before\nblockquote line\nafter\nprint(1)\nEnd"
    entities3 = [
        {"type": "plain", "text": "Before\n"},
        {"type": "blockquote", "text": "blockquote line"},
        {"type": "plain", "text": "\nafter\n"},
        {"type": "pre", "text": "print(1)", "language": "python"},
        {"type": "plain", "text": "\nEnd"},
    ]
    text4 = "Self https://notes.example.com/posts/999 and https://ext.example/b"
    text_album = "Album caption"
    entities_album = [
        {"type": "plain", "text": "Album "},
        {"type": "bold", "text": "caption"},
    ]

    messages = [
        {"id": 1, "type": "service", "action": "create_channel"},
        {
            "id": 2,
            "type": "message",
            "date_unixtime": "1700000000",
            "text": text2,
            "text_entities": entities2,
        },
        {
            "id": 3,
            "type": "message",
            "date_unixtime": "1700000010",
            "text": text3,
            "text_entities": entities3,
        },
        {"id": 4, "type": "message", "date_unixtime": "1700000020", "text": text4},
        {
            "id": 5,
            "type": "message",
            "date_unixtime": "1700000030",
            "text": text_album,
            "text_entities": entities_album,
            "photo": "photo1.jpg",
        },
        {
            "id": 6,
            "type": "message",
            "date_unixtime": "1700000030",
            "text": "",
            "photo": "photo2.jpg",
        },
        {
            "id": 7,
            "type": "message",
            "date_unixtime": "1700000040",
            "text": "Exif photo",
            "photo": "rot.jpg",
        },
        {
            "id": 8,
            "type": "message",
            "date_unixtime": "1700000050",
            "text": "Animated gif",
            "photo": "anim.gif",
        },
        {
            "id": 9,
            "type": "message",
            "date_unixtime": "1700000060",
            "text": "Scan document",
            "file": "scan.png",
            "file_name": "scan.png",
            "mime_type": "image/png",
        },
        {
            "id": 10,
            "type": "message",
            "date_unixtime": "1700000070",
            "text": "See pdf",
            "file": "paper.pdf",
            "file_name": "paper.pdf",
            "mime_type": "application/pdf",
        },
        {
            "id": 11,
            "type": "message",
            "date_unixtime": "1700000080",
            "text": "Voice note",
            "media_type": "voice_message",
            "mime_type": "audio/ogg",
            "file": "voice.ogg",
        },
        {
            "id": 12,
            "type": "message",
            "date_unixtime": "1700000090",
            "text": "Wav audio",
            "media_type": "audio_file",
            "mime_type": "audio/wav",
            "file": "audio.wav",
            "file_name": "audio.wav",
        },
        {
            "id": 13,
            "type": "message",
            "date_unixtime": "1700000100",
            "text": "Mp3 audio",
            "media_type": "audio_file",
            "mime_type": "audio/mpeg",
            "file": "audio.mp3",
            "file_name": "audio.mp3",
        },
        {
            "id": 14,
            "type": "message",
            "date_unixtime": "1700000110",
            "text": "Small video",
            "media_type": "video_file",
            "mime_type": "video/mp4",
            "file": "small.mp4",
            "file_name": "small.mp4",
        },
        {
            "id": 15,
            "type": "message",
            "date_unixtime": "1700000120",
            "text": "Big video",
            "media_type": "video_file",
            "mime_type": "video/mp4",
            "file": "big.mp4",
            "file_name": "big.mp4",
            "thumbnail": "thumb.jpg",
        },
        {
            "id": 16,
            "type": "message",
            "date_unixtime": "1700000130",
            "text": "Sticker post",
            "file": "(File not included. Change data exporting settings to download.)",
            "file_name": "s.tgs",
            "media_type": "sticker",
            "mime_type": "application/x-tgsticker",
            "sticker_emoji": "🎉",
        },
        {
            "id": 17,
            "type": "message",
            "date_unixtime": "1700000140",
            "text": "",
            "file": "sticker.webp",
            "file_name": "sticker.webp",
            "media_type": "sticker",
            "mime_type": "image/webp",
            "sticker_emoji": "🐱",
        },
        {
            "id": 18,
            "type": "message",
            "date_unixtime": "1700000150",
            "text": "Reply to first",
            "reply_to_message_id": 2,
        },
        {
            "id": 19,
            "type": "message",
            "date_unixtime": "1700000160",
            "text": "Reply to missing",
            "reply_to_message_id": 1,
        },
        {
            "id": 20,
            "type": "message",
            "date_unixtime": "1700000170",
            "text": "Skip me #tgonly",
        },
        {
            "id": 21,
            "type": "message",
            "date_unixtime": "1700000180",
            "text": "Missing visual",
            "photo": "(File not included. Change data exporting settings to download.)",
        },
        {
            "id": 22,
            "type": "message",
            "date_unixtime": "1700000190",
            "text": "Forwarded note",
            "forwarded_from": "Original Channel",
        },
    ]
    export = {"name": "Full Matrix", "messages": messages}
    export_json = export_dir / "result.json"
    export_json.write_text(json.dumps(export, ensure_ascii=False), encoding="utf-8")
    return export_json, export


def test_backfill_export_full_media_formatting_matrix_and_updates(
    e2e: E2EHarness, tmp_path: Path
) -> None:
    export_json, export = _build_export(tmp_path)
    e2e.write_env(
        MAX_IMAGE_DIM="64",
        MAX_VIDEO_MB="0.05",
        MAX_AUDIO_MB="1",
        ALBUM_DEBOUNCE_SECONDS="0.05",
    )

    # Dry-run with media estimation must not write anything.
    dry = e2e.run_cli(
        "backfill-export",
        str(export_json),
        "--dry-run",
        "--estimate-media",
        "--delay",
        "0",
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "dry_run" in dry.stdout
    assert len(e2e.atoll.posts) == 0
    assert len(e2e.atoll.uploads) == 0
    assert e2e.status_json()["synced_atoll_posts"] == 0

    result = e2e.run_cli("backfill-export", str(export_json), "--delay", "0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(e2e.atoll.posts) == 18, result.stdout
    assert len(e2e.atoll.uploads) == 10, [
        (u["filename"], u["content_type"]) for u in e2e.atoll.uploads
    ]
    assert "skipped_filtered" in result.stdout
    assert "skipped_empty" in result.stdout

    # Formatting with UTF-16 entities (CJK + emoji).
    p2 = e2e.post_with_content("你好 😀")
    assert "**bold**" in p2["content"]
    assert "*italic*" in p2["content"]
    assert "`代码`" in p2["content"]
    assert "[link](https://ext.example/a)" in p2["content"]
    assert {"rel": "quote", "url": "https://ext.example/a"} in p2["refs"]

    p3 = e2e.post_with_content("blockquote line")
    assert "> blockquote line" in p3["content"]
    assert "```python\nprint(1)\n```" in p3["content"]

    p4 = e2e.post_with_content("Self https://notes.example.com")
    assert p4["refs"] == [{"rel": "quote", "url": "https://ext.example/b"}]

    # Album is merged into one post with two uploaded WebP images and sibling DB rows.
    albums = [p for p in e2e.atoll.posts if "Album " in p["content"]]
    assert len(albums) == 1
    album = albums[0]
    assert album["content"].startswith("Album **caption**") or "**caption**" in album["content"]
    assert len(album["media"]) == 2
    for mid in album["media"]:
        upload = e2e.upload_for_media_id(mid)
        assert upload["content_type"] == "image/webp"
        assert upload["data"].startswith(b"RIFF") and upload["data"][8:12] == b"WEBP"
    rows = {row["tg_msg_id"]: row for row in e2e.db_rows()}
    assert rows[5]["atoll_url"] == album["url"]
    assert rows[6]["atoll_url"] == album["url"]
    assert rows[5]["media_ids_json"] == rows[6]["media_ids_json"]
    assert json.loads(rows[5]["media_ids_json"]) == album["media"]

    # EXIF orientation + resize to MAX_IMAGE_DIM=64 -> 32x64 portrait WebP.
    p7 = e2e.post_with_content("Exif photo")
    assert len(p7["media"]) == 1
    up7 = e2e.upload_for_media_id(p7["media"][0])
    assert up7["content_type"] == "image/webp"
    with Image.open(io.BytesIO(up7["data"])) as img:
        assert img.size == (32, 64)

    # Animated GIF within size limit is preserved as GIF.
    p8 = e2e.post_with_content("Animated gif")
    p8_media_before = list(p8["media"])
    up8 = e2e.upload_for_media_id(p8["media"][0])
    assert up8["content_type"] == "image/gif"
    assert up8["sniffed"] == "image/gif"
    assert up8["data"] == fx.animated_gif_bytes()

    # Image document is treated as a photo and converted to WebP.
    p9 = e2e.post_with_content("Scan document")
    up9 = e2e.upload_for_media_id(p9["media"][0])
    assert up9["sniffed"] == "image/webp"

    # PDF document is never uploaded, only a fallback note + link.
    p10 = e2e.post_with_content("See pdf")
    assert p10["media"] == []
    assert "[Attachment (paper.pdf)](https://notes.example.com/posts/10)" in p10["content"]

    # Voice/audio transcoding rules.
    p11 = e2e.post_with_content("Voice note")
    up11 = e2e.upload_for_media_id(p11["media"][0])
    assert up11["content_type"] == "audio/mpeg"
    assert up11["sniffed"] == "audio/mpeg"
    assert up11["filename"].endswith(".mp3")
    p12 = e2e.post_with_content("Wav audio")
    up12 = e2e.upload_for_media_id(p12["media"][0])
    assert up12["content_type"] == "audio/mpeg"
    assert up12["data"] != fx.wav_bytes()
    p13 = e2e.post_with_content("Mp3 audio")
    up13 = e2e.upload_for_media_id(p13["media"][0])
    assert up13["content_type"] == "audio/mpeg"
    assert up13["data"] == fx.mp3_bytes()

    # Small MP4 uploaded directly; oversized MP4 becomes WebP thumbnail + fallback link.
    p14 = e2e.post_with_content("Small video")
    up14 = e2e.upload_for_media_id(p14["media"][0])
    assert up14["content_type"] == "video/mp4"
    assert up14["data"] == fx.mp4_bytes()
    p15 = e2e.post_with_content("Big video")
    assert "[View full video](https://notes.example.com/posts/15)" in p15["content"]
    assert len(p15["media"]) == 1
    up15 = e2e.upload_for_media_id(p15["media"][0])
    assert up15["content_type"] == "image/webp"
    assert up15["filename"].endswith("_thumb.webp")
    assert sum(1 for u in e2e.atoll.uploads if u["sniffed"] == "video/mp4") == 1

    # Animated .tgs sticker keeps its emoji as a note; static sticker skipped by default.
    p16 = e2e.post_with_content("Sticker post")
    assert p16["media"] == []
    assert "🎉" in p16["content"]
    assert "🐱" not in " ".join(str(p["content"]) for p in e2e.atoll.posts)
    assert not any(row["tg_msg_id"] == 17 for row in e2e.db_rows())

    # Reply resolution: synced parent -> Atoll URL, unsynced -> public mirror fallback.
    p18 = e2e.post_with_content("Reply to first")
    assert p18["refs"] == [{"rel": "reply", "url": p2["url"]}]
    p19 = e2e.post_with_content("Reply to missing")
    assert p19["refs"] == [{"rel": "reply", "url": "https://notes.example.com/posts/1"}]

    # Missing photo placeholder -> View original post fallback.
    p21 = e2e.post_with_content("Missing visual")
    assert "[View original post](https://notes.example.com/posts/21)" in p21["content"]

    # Forwarded header + hashtag skip.
    p22 = e2e.post_with_content("Forwarded note")
    assert p22["content"].startswith("*Forwarded from Original Channel*")
    assert e2e.status_json()["synced_atoll_posts"] == 18

    # Idempotent rerun: no new posts / uploads.
    uploads_before = len(e2e.atoll.uploads)
    rerun = e2e.run_cli("backfill-export", str(export_json), "--delay", "0")
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert "skipped_exists" in rerun.stdout
    assert len(e2e.atoll.posts) == 18
    assert len(e2e.atoll.uploads) == uploads_before

    # update-existing with no changes -> skipped_unchanged and no post_update.
    unchanged = e2e.run_cli(
        "backfill-export", str(export_json), "--delay", "0", "--update-existing"
    )
    assert unchanged.returncode == 0, unchanged.stdout + unchanged.stderr
    assert "skipped_unchanged" in unchanged.stdout
    assert len(e2e.atoll.updates) == 0

    # Caption-only edit reuses existing media IDs without re-uploading.
    for msg in export["messages"]:
        if msg["id"] == 7:
            msg["text"] = "Exif photo edited"
            msg["text_entities"] = [{"type": "plain", "text": "Exif photo edited"}]
    export_json.write_text(json.dumps(export, ensure_ascii=False), encoding="utf-8")
    edited = e2e.run_cli(
        "backfill-export", str(export_json), "--delay", "0", "--update-existing"
    )
    assert edited.returncode == 0, edited.stdout + edited.stderr
    assert "updated" in edited.stdout
    assert len(e2e.atoll.uploads) == uploads_before
    assert len(e2e.atoll.updates) == 1
    upd = e2e.atoll.updates[0]
    assert upd["url"] == p7["url"]
    assert upd["content"] == "Exif photo edited"
    assert upd["media"] == p7["media"]
    assert "quotes" in upd

    # Media replacement edit re-uploads the new image and updates media IDs.
    # Use a distinct file name to change the media fingerprint.
    (export_json.parent / "anim2.gif").write_bytes(fx.animated_gif_bytes())
    for msg in export["messages"]:
        if msg["id"] == 8:
            msg["photo"] = "anim2.gif"
    export_json.write_text(json.dumps(export, ensure_ascii=False), encoding="utf-8")
    media_edit = e2e.run_cli(
        "backfill-export", str(export_json), "--delay", "0", "--update-existing"
    )
    assert media_edit.returncode == 0, media_edit.stdout + media_edit.stderr
    assert len(e2e.atoll.uploads) == uploads_before + 1
    assert len(e2e.atoll.updates) == 2
    upd2 = e2e.atoll.updates[1]
    assert upd2["url"] == p8["url"]
    assert len(upd2["media"]) == 1 and upd2["media"] != p8_media_before

    # Uploaded objects all passed mock Atoll content sniffing (no OggS).
    assert not any(u["data"].startswith(b"OggS") for u in e2e.atoll.uploads)


def test_backfill_export_ranges_reconcile_no_reconcile_and_sync_stickers(
    e2e: E2EHarness, tmp_path: Path
) -> None:
    export_dir = tmp_path / "export-small"
    export_dir.mkdir()
    (export_dir / "sticker.webp").write_bytes(fx.webp_bytes())
    messages = [
        {
            "id": 1,
            "type": "message",
            "date_unixtime": "1700010000",
            "text": "First post",
        },
        {
            "id": 2,
            "type": "message",
            "date_unixtime": "1700011000",
            "text": "Second post",
        },
        {
            "id": 3,
            "type": "message",
            "date_unixtime": "1700012000",
            "text": "Third post",
        },
        {
            "id": 4,
            "type": "message",
            "date_unixtime": "1700013000",
            "text": "",
            "file": "sticker.webp",
            "file_name": "sticker.webp",
            "media_type": "sticker",
            "mime_type": "image/webp",
            "sticker_emoji": "😀",
        },
    ]
    export = {"name": "Small", "messages": messages}
    export_json = export_dir / "result.json"
    export_json.write_text(json.dumps(export), encoding="utf-8")

    # Pre-seed Atoll with a post matching id 2 (same timestamp + content).
    e2e.atoll.add_existing_post(
        "https://mock.atoll.test/p/preexisting-2",
        "2023-11-15T01:16:40Z",
        "Second post",
    )
    e2e.atoll.post_list_page_size = 1
    preview = e2e.run_cli("backfill-export", str(export_json), "--dry-run", "--limit", "1")
    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert "Prepared 1 post" in preview.stdout
    assert "msg=[1]" in preview.stdout
    assert len(e2e.atoll.posts) == 1

    # Reconcile matches existing id 2 without creating a duplicate.
    real = e2e.run_cli(
        "backfill-export", str(export_json), "--min-id", "2", "--max-id", "3", "--delay", "0"
    )
    assert real.returncode == 0, real.stdout + real.stderr
    assert "reconciled" in real.stdout
    assert "created" in real.stdout
    assert len(e2e.atoll.posts) == 2
    rows = {row["tg_msg_id"]: row for row in e2e.db_rows()}
    assert rows[2]["atoll_url"] == "https://mock.atoll.test/p/preexisting-2"
    assert rows[2]["source"] == "backfill_export"
    assert rows[3]["atoll_url"] == "https://mock.atoll.test/p/2"
    assert 1 not in rows

    # --no-reconcile skips matching and creates a duplicate post.
    e2e.atoll.add_existing_post(
        "https://mock.atoll.test/p/preexisting-1",
        "2023-11-15T01:00:00Z",
        "First post",
    )
    nr = e2e.run_cli(
        "backfill-export", str(export_json), "--min-id", "1", "--max-id", "1",
        "--no-reconcile", "--delay", "0",
    )
    assert nr.returncode == 0, nr.stdout + nr.stderr
    assert "created" in nr.stdout
    assert any(p["url"].startswith("https://mock.atoll.test/p/") for p in e2e.atoll.posts)
    assert sum(1 for p in e2e.atoll.posts if p["content"] == "First post") == 2

    # SYNC_STICKERS=true uploads a static WebP sticker.
    e2e.write_env(SYNC_STICKERS="true", MAX_IMAGE_DIM="64")
    stick = e2e.run_cli(
        "backfill-export", str(export_json), "--min-id", "4", "--max-id", "4",
        "--no-reconcile", "--delay", "0",
    )
    assert stick.returncode == 0, stick.stdout + stick.stderr
    assert "created" in stick.stdout
    # Sticker-only post has no caption, only uploaded media.
    new_posts = [
        p
        for p in e2e.atoll.posts
        if p["url"]
        not in {"https://mock.atoll.test/p/preexisting-1", "https://mock.atoll.test/p/preexisting-2"}
    ]
    acquired = [p for p in new_posts if p["media"] and p["content"] == ""]
    assert acquired, new_posts
    up = e2e.upload_for_media_id(acquired[0]["media"][0])
    assert up["content_type"] == "image/webp"

    # Limit/range dry-run sanity: --limit with filtered window.
    assert e2e.run_cli("backfill-export", str(export_json), "--dry-run", "--limit", "2").returncode == 0


def test_backfill_export_media_fallbacks_and_webm(e2e: E2EHarness, tmp_path: Path) -> None:
    export_dir = tmp_path / "export-fallback"
    export_dir.mkdir()
    (export_dir / "corrupt.jpg").write_bytes(b"this is not a valid jpeg")
    (export_dir / "audio.wav").write_bytes(fx.wav_bytes())
    (export_dir / "clip.webm").write_bytes(fx.webm_bytes())
    export = {
        "name": "Fallbacks",
        "messages": [
            {
                "id": 1,
                "type": "message",
                "date_unixtime": "1700020000",
                "text": "Corrupt photo",
                "photo": "corrupt.jpg",
            },
            {
                "id": 2,
                "type": "message",
                "date_unixtime": "1700020100",
                "text": "Oversize audio",
                "media_type": "audio_file",
                "mime_type": "audio/wav",
                "file": "audio.wav",
                "file_name": "audio.wav",
            },
            {
                "id": 3,
                "type": "message",
                "date_unixtime": "1700020200",
                "text": "Webm video",
                "media_type": "video_file",
                "mime_type": "video/webm",
                "file": "clip.webm",
                "file_name": "clip.webm",
            },
        ],
    }
    export_json = export_dir / "result.json"
    export_json.write_text(json.dumps(export), encoding="utf-8")
    e2e.write_env(MAX_AUDIO_MB="0.001", MAX_VIDEO_MB="0.05", MAX_IMAGE_DIM="200")

    res = e2e.run_cli("backfill-export", str(export_json), "--delay", "0")
    assert res.returncode == 0, res.stdout + res.stderr
    assert len(e2e.atoll.posts) == 3
    assert len(e2e.atoll.uploads) == 1

    bad = e2e.post_with_content("Corrupt photo")
    assert bad["media"] == []
    assert "[Image (corrupt.jpg)](https://notes.example.com/posts/1)" in bad["content"]

    big_audio = e2e.post_with_content("Oversize audio")
    assert big_audio["media"] == []
    assert "[Audio (audio.wav)](https://notes.example.com/posts/2)" in big_audio["content"]

    webm = e2e.post_with_content("Webm video")
    up = e2e.upload_for_media_id(webm["media"][0])
    assert up["content_type"] == "video/webm"
    assert up["sniffed"] == "video/webm"
    assert up["data"] == fx.webm_bytes()
    assert up["filename"] == "clip.webm"
