from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image

from tests.e2e import fixtures as fx
from tests.e2e.harness import E2EHarness, wait_until

CHANNEL_CHAT = {"id": -100555, "username": "mock_channel", "type": "channel"}


def _channel_update(
    update_id: int,
    msg_id: int,
    *,
    text: str | None = None,
    caption: str | None = None,
    entities: list[dict[str, Any]] | None = None,
    caption_entities: list[dict[str, Any]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": msg_id,
        "date": 1700000000 + msg_id,
        "chat": dict(CHANNEL_CHAT),
    }
    if caption is not None:
        msg["caption"] = caption
        if caption_entities:
            msg["caption_entities"] = caption_entities
    elif text is not None:
        msg["text"] = text
        if entities:
            msg["entities"] = entities
    msg.update(extra)
    return {"update_id": update_id, "channel_post": msg}


def _edited_update(
    update_id: int,
    msg_id: int,
    *,
    text: str | None = None,
    caption: str | None = None,
    entities: list[dict[str, Any]] | None = None,
    caption_entities: list[dict[str, Any]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    upd = _channel_update(
        update_id,
        msg_id,
        text=text,
        caption=caption,
        entities=entities,
        caption_entities=caption_entities,
        **extra,
    )
    return {
        "update_id": update_id,
        "edited_channel_post": upd["channel_post"],
    }


def _photo(
    file_id: str,
    unique_id: str,
    width: int = 200,
    height: int = 100,
    size: int | None = 1000,
) -> list[dict[str, Any]]:
    largest: dict[str, Any] = {
        "file_id": file_id,
        "file_unique_id": unique_id,
        "width": width,
        "height": height,
    }
    if size is not None:
        largest["file_size"] = size
    return [
        {
            "file_id": f"{file_id}_small",
            "file_unique_id": f"{unique_id}_s",
            "width": 10,
            "height": 10,
            "file_size": 10,
        },
        largest,
    ]


def _wait_post(e2e: E2EHarness, needle: str, *, timeout: float = 8.0) -> dict[str, Any]:
    wait_until(
        lambda: any(needle in str(p.get("content", "")) for p in e2e.atoll.posts),
        timeout=timeout,
        message=f"Atoll post containing {needle!r}",
    )
    return e2e.post_with_content(needle)


def test_run_live_channel_posts_media_albums_and_edits(
    e2e: E2EHarness, tmp_path: Path
) -> None:
    tg = e2e.telegram
    img = fx.jpeg_bytes((200, 100), (210, 60, 60))
    tg.add_file("photo_1", "photos/p1.jpg", img)
    tg.add_file("alb_p1", "photos/a1.jpg", fx.jpeg_bytes((120, 90), (20, 200, 20)))
    tg.add_file("alb_p2", "photos/a2.jpg", fx.jpeg_bytes((90, 120), (20, 20, 200)))
    tg.add_file("single_photo", "photos/single.jpg", fx.jpeg_bytes((160, 80), (200, 200, 20)))
    tg.add_file("voice_1", "voice/v1.oga", fx.ogg_opus_bytes())
    tg.add_file("audio_1", "audio/a1.wav", fx.wav_bytes())
    tg.add_file("smallvid", "video/small.mp4", fx.mp4_bytes())
    tg.add_file("thumb_small", "video/small_thumb.jpg", fx.jpeg_bytes((64, 48)))
    tg.add_file("thumb_big", "video/big_thumb.jpg", fx.jpeg_bytes((64, 48), (9, 9, 9)))
    tg.add_file("scan_doc", "docs/scan.png", fx.png_bytes())
    tg.add_file("too_big_photo", "", b"", error="Bad Request: file is too big")
    # `single_photo_new` intentionally not registered: edit must not download it.
    # `bigvid` registered but must not be requested because file_size exceeds MAX_VIDEO_MB.
    tg.add_file("bigvid", "video/big.mp4", fx.mp4_bytes() + b"\0" * 60_000)

    e2e.write_env(
        TELEGRAM_CHANNEL_ID="-100555",
        ALBUM_DEBOUNCE_SECONDS="0.4",
        NOTIFY_POLL_SECONDS="0",
        MAX_IMAGE_DIM="64",
        MAX_VIDEO_MB="0.05",
        MAX_AUDIO_MB="1",
        LOG_LEVEL="INFO",
    )
    bridge = e2e.start_run()
    try:
        wait_until(lambda: len(tg.get_updates_calls) >= 1, message="initial getUpdates")

        # 1. Text + UTF-16 entities + external quote link.
        text = "Hello 世界 😀 bold site https://ext.example/live #keep"
        ents = [
            fx.entity_for(text, "bold", "bold"),
            fx.entity_for(text, "site", "text_link", url="https://ext.example/live"),
            fx.entity_for(text, "#keep", "hashtag"),
        ]
        tg.push_update(_channel_update(1000, 500, text=text, entities=ents))
        p_text = _wait_post(e2e, "Hello 世界 😀")
        assert "**bold**" in p_text["content"]
        assert "[site](https://ext.example/live)" in p_text["content"]
        assert {"rel": "quote", "url": "https://ext.example/live"} in p_text["refs"]
        assert p_text["published_at"] == "2023-11-14T22:21:40Z"
        assert p_text["audience"] == "public"
        e2e.wait_state("last_update_id", "1000")

        # 2. Unrelated chat (and wrong id with same username) is ignored.
        other = _channel_update(
            1001, 501, text="Other channel post",
        )
        other["channel_post"]["chat"] = {"id": -100999, "username": "other_channel", "type": "channel"}
        tg.push_update(other)
        e2e.wait_state("last_update_id", "1001")
        wrong_id = _channel_update(1002, 502, text="Wrong id same username")
        wrong_id["channel_post"]["chat"] = {"id": -100999, "username": "mock_channel", "type": "channel"}
        tg.push_update(wrong_id)
        e2e.wait_state("last_update_id", "1002")
        assert not any("Other channel" in str(p["content"]) for p in e2e.atoll.posts)
        assert not any("Wrong id" in str(p["content"]) for p in e2e.atoll.posts)

        # 3. link_preview disabled suppresses quote ref.
        tg.push_update(
            _channel_update(
                1003,
                503,
                text="No preview https://ext.example/skip",
                link_preview_options={"is_disabled": True},
            )
        )
        p_noprev = _wait_post(e2e, "No preview")
        assert not any(r.get("rel") == "quote" for r in p_noprev["refs"])
        e2e.wait_state("last_update_id", "1003")

        # 4. Hashtag skip advances watermark without creating a post.
        tg.push_update(_channel_update(1004, 504, text="Hidden #nosync"))
        e2e.wait_state("last_update_id", "1004")
        assert not any("Hidden" in str(p["content"]) for p in e2e.atoll.posts)

        # 5. Replies resolve synced URL or mirror fallback.
        tg.push_update(
            _channel_update(
                1005,
                505,
                text="Reply to 500",
                reply_to_message={"message_id": 500},
            )
        )
        p_reply = _wait_post(e2e, "Reply to 500")
        assert p_reply["refs"] == [{"rel": "reply", "url": p_text["url"]}]
        e2e.wait_state("last_update_id", "1005")

        tg.push_update(
            _channel_update(
                1006,
                506,
                text="Reply orphan",
                reply_to_message={"message_id": 9999},
            )
        )
        p_orphan = _wait_post(e2e, "Reply orphan")
        assert p_orphan["refs"] == [{"rel": "reply", "url": "https://notes.example.com/posts/9999"}]
        e2e.wait_state("last_update_id", "1006")

        # 6. Forward origin header.
        tg.push_update(
            _channel_update(
                1007,
                507,
                text="Forwarded live",
                forward_origin={
                    "type": "channel",
                    "chat": {"title": "Live Source", "username": "live_source"},
                },
            )
        )
        p_fwd = _wait_post(e2e, "Forwarded live")
        assert p_fwd["content"].startswith("*Forwarded from Live Source*")
        e2e.wait_state("last_update_id", "1007")

        # 7. Poll + location fallback notes.
        tg.push_update(
            _channel_update(
                1008,
                508,
                text="",
                poll={"question": "Best color?", "options": []},
            )
        )
        wait_until(lambda: any("Best color?" in str(p["content"]) for p in e2e.atoll.posts))
        assert "**Poll:** Best color?" in e2e.post_with_content("Best color?")["content"]
        e2e.wait_state("last_update_id", "1008")

        tg.push_update(
            _channel_update(1009, 509, location={"latitude": 1.25, "longitude": 2.5})
        )
        p_loc = _wait_post(e2e, "Location:")
        assert "`1.25, 2.5`" in p_loc["content"]
        e2e.wait_state("last_update_id", "1009")

        # 8. Live photo download -> WebP resize.
        tg.push_update(
            _channel_update(
                1010,
                510,
                caption="Photo caption",
                caption_entities=[fx.entity_for("Photo caption", "caption", "bold")],
                photo=_photo("photo_1", "u_photo1"),
            )
        )
        p_photo = _wait_post(e2e, "Photo **caption**")
        assert len(p_photo["media"]) == 1
        up_photo = e2e.upload_for_media_id(p_photo["media"][0])
        assert up_photo["content_type"] == "image/webp"
        with Image.open(io.BytesIO(up_photo["data"])) as im:
            assert im.size == (64, 32)
        assert "photo_1" in tg.get_file_calls
        assert "photos/p1.jpg" in tg.downloads
        e2e.wait_state("last_update_id", "1010")

        # 9. Live voice OGG -> MP3.
        tg.push_update(
            _channel_update(
                1011,
                511,
                caption="Voice caption",
                voice={
                    "file_id": "voice_1",
                    "file_unique_id": "u_voice1",
                    "mime_type": "audio/ogg",
                    "file_size": len(fx.ogg_opus_bytes()),
                },
            )
        )
        p_voice = _wait_post(e2e, "Voice caption")
        up_voice = e2e.upload_for_media_id(p_voice["media"][0])
        assert up_voice["content_type"] == "audio/mpeg"
        assert up_voice["sniffed"] == "audio/mpeg"
        e2e.wait_state("last_update_id", "1011")

        # 10. Live WAV audio -> MP3 with alt title.
        tg.push_update(
            _channel_update(
                1012,
                512,
                caption="Audio caption",
                audio={
                    "file_id": "audio_1",
                    "file_unique_id": "u_audio1",
                    "mime_type": "audio/wav",
                    "file_size": len(fx.wav_bytes()),
                    "title": "Wav title",
                    "file_name": "a1.wav",
                },
            )
        )
        p_audio = _wait_post(e2e, "Audio caption")
        up_audio = e2e.upload_for_media_id(p_audio["media"][0])
        assert up_audio["content_type"] == "audio/mpeg"
        assert up_audio["alt"] == "Wav title"
        e2e.wait_state("last_update_id", "1012")

        # 11. Small video uploaded directly; big video only thumb + link.
        tg.push_update(
            _channel_update(
                1013,
                513,
                caption="Small video live",
                video={
                    "file_id": "smallvid",
                    "file_unique_id": "u_smallvid",
                    "mime_type": "video/mp4",
                    "file_size": len(fx.mp4_bytes()),
                    "file_name": "small.mp4",
                    "thumbnail": {"file_id": "thumb_small"},
                },
            )
        )
        p_smallvid = _wait_post(e2e, "Small video live")
        up_smallvid = e2e.upload_for_media_id(p_smallvid["media"][0])
        assert up_smallvid["content_type"] == "video/mp4"
        e2e.wait_state("last_update_id", "1013")

        tg.push_update(
            _channel_update(
                1014,
                514,
                caption="Big video live",
                video={
                    "file_id": "bigvid",
                    "file_unique_id": "u_bigvid",
                    "mime_type": "video/mp4",
                    "file_size": 100_000,
                    "file_name": "big.mp4",
                    "thumbnail": {"file_id": "thumb_big"},
                },
            )
        )
        p_bigvid = _wait_post(e2e, "Big video live")
        assert "[View full video](https://notes.example.com/posts/514)" in p_bigvid["content"]
        up_big_thumb = e2e.upload_for_media_id(p_bigvid["media"][0])
        assert up_big_thumb["content_type"] == "image/webp"
        assert up_big_thumb["filename"].endswith("_thumb.webp")
        assert "bigvid" not in tg.get_file_calls
        assert "thumb_big" in tg.get_file_calls
        e2e.wait_state("last_update_id", "1014")

        # 12. PDF document not downloaded; image document processed as photo.
        tg.push_update(
            _channel_update(
                1015,
                515,
                caption="PDF live",
                document={
                    "file_id": "doc_pdf",
                    "file_unique_id": "u_pdf",
                    "file_name": "report.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 5000,
                },
            )
        )
        p_pdf = _wait_post(e2e, "PDF live")
        assert p_pdf["media"] == []
        assert "[Attachment (report.pdf)](https://notes.example.com/posts/515)" in p_pdf["content"]
        assert "doc_pdf" not in tg.get_file_calls
        e2e.wait_state("last_update_id", "1015")

        tg.push_update(
            _channel_update(
                1016,
                516,
                caption="Scan image doc",
                document={
                    "file_id": "scan_doc",
                    "file_unique_id": "u_scan",
                    "file_name": "scan.png",
                    "mime_type": "image/png",
                    "file_size": len(fx.png_bytes()),
                },
            )
        )
        p_scan = _wait_post(e2e, "Scan image doc")
        assert e2e.upload_for_media_id(p_scan["media"][0])["sniffed"] == "image/webp"
        e2e.wait_state("last_update_id", "1016")

        # 13. Animated .tgs sticker note; static sticker not downloaded by default.
        tg.push_update(
            _channel_update(
                1017,
                517,
                text="Sticker live",
                sticker={
                    "file_id": "tgs1",
                    "file_unique_id": "u_tgs",
                    "is_animated": True,
                    "emoji": "🔥",
                    "file_size": 100,
                },
            )
        )
        p_sticker = _wait_post(e2e, "Sticker live")
        assert p_sticker["media"] == []
        assert "🔥" in p_sticker["content"]
        assert "tgs1" not in tg.get_file_calls
        e2e.wait_state("last_update_id", "1017")

        tg.push_update(
            _channel_update(
                1018,
                518,
                text="Static sticker live",
                sticker={
                    "file_id": "st_webp",
                    "file_unique_id": "u_st",
                    "is_video": False,
                    "emoji": "🐱",
                    "file_size": 100,
                },
            )
        )
        p_st = _wait_post(e2e, "Static sticker live")
        assert p_st["media"] == []
        assert "st_webp" not in tg.get_file_calls
        e2e.wait_state("last_update_id", "1018")

        # 14. Telegram getFile "file is too big" -> text fallback, no upload.
        uploads_before_too_big = len(e2e.atoll.uploads)
        tg.push_update(
            _channel_update(
                1019,
                519,
                caption="Too big photo",
                photo=_photo("too_big_photo", "u_toobig", size=None),  # type: ignore[arg-type]
            )
        )
        p_too_big = _wait_post(e2e, "Too big photo")
        assert "[View image](https://notes.example.com/posts/519)" in p_too_big["content"]
        assert len(e2e.atoll.uploads) == uploads_before_too_big
        e2e.wait_state("last_update_id", "1019")

        # 15. Album debounce merges two channel_post updates into one Atoll post.
        tg.push_update(
            _channel_update(
                1020,
                520,
                caption="Live album",
                caption_entities=[fx.entity_for("Live album", "album", "bold")],
                media_group_id="album-live",
                photo=_photo("alb_p1", "u_alb1", width=120, height=90),
            )
        )
        tg.push_update(
            _channel_update(
                1021,
                521,
                caption="",
                media_group_id="album-live",
                photo=_photo("alb_p2", "u_alb2", width=90, height=120),
            )
        )
        p_album = _wait_post(e2e, "Live **album**", timeout=8.0)
        assert len(p_album["media"]) == 2
        assert all(
            e2e.upload_for_media_id(mid)["content_type"] == "image/webp"
            for mid in p_album["media"]
        )
        album_creates = [p for p in e2e.atoll.posts if "Live **album**" in str(p["content"])]
        assert len(album_creates) == 1
        e2e.wait_state("last_update_id", "1021", timeout=8.0)
        rows = {row["tg_msg_id"]: row for row in e2e.db_rows()}
        assert rows[520]["atoll_url"] == p_album["url"]
        assert rows[521]["atoll_url"] == p_album["url"]
        album_media_before = list(p_album["media"])
        uploads_before_album_edit = len(e2e.atoll.uploads)

        # 16. Album edit preserves all existing media (omits media field).
        tg.push_update(
            _edited_update(
                1022,
                520,
                caption="Live album edited",
                caption_entities=[fx.entity_for("Live album edited", "edited", "bold")],
                media_group_id="album-live",
                photo=_photo("alb_p1", "u_alb1", width=120, height=90),
            )
        )
        wait_until(lambda: len(e2e.atoll.updates) >= 1, message="album post_update")
        album_upd = e2e.atoll.updates[0]
        assert album_upd["url"] == p_album["url"]
        assert "**edited**" in album_upd["content"]
        assert "media" not in album_upd
        assert len(e2e.atoll.uploads) == uploads_before_album_edit
        assert list(e2e.post_with_content("**edited**")["media"]) == album_media_before
        e2e.wait_state("last_update_id", "1022")

        # 17. Single photo caption-only edit reuses existing media without downloading.
        tg.push_update(
            _channel_update(
                1023,
                530,
                caption="Caption before",
                photo=_photo("single_photo", "u_single", width=160, height=80),
            )
        )
        p_single = _wait_post(e2e, "Caption before")
        single_media_before = list(p_single["media"])
        uploads_before_edit = len(e2e.atoll.uploads)

        tg.push_update(
            _edited_update(
                1024,
                530,
                caption="Caption after",
                caption_entities=[fx.entity_for("Caption after", "after", "bold")],
                photo=_photo("single_photo_new", "u_single", width=160, height=80),
            )
        )
        wait_until(lambda: len(e2e.atoll.updates) >= 2, message="single photo post_update")
        single_upd = e2e.atoll.updates[1]
        assert single_upd["url"] == p_single["url"]
        assert single_upd["content"] == "Caption **after**"
        assert single_upd["media"] == single_media_before
        assert len(e2e.atoll.uploads) == uploads_before_edit
        assert "single_photo_new" not in tg.get_file_calls
        e2e.wait_state("last_update_id", "1024")

        # 18. Edit for unsynced message is a no-op but advances watermark.
        tg.push_update(_edited_update(1025, 9999, text="Ghost edit"))
        e2e.wait_state("last_update_id", "1025")
        assert len(e2e.atoll.updates) == 2

        # 19. Graceful SIGTERM shutdown.
        rc = bridge.stop()
        assert rc == 0, bridge.log_text()
        assert "Bridge stopped cleanly" in bridge.log_text()
    finally:
        if bridge.proc.poll() is None:
            bridge.proc.kill()
            bridge.proc.wait(timeout=5)

    stats = e2e.status_json()
    assert stats["synced_atoll_posts"] == 19
    assert stats["last_update_id"] == "1025"
