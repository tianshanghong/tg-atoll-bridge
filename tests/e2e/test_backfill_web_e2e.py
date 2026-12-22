from __future__ import annotations

from pathlib import Path

from tests.e2e import fixtures as fx
from tests.e2e.harness import E2EHarness


def _message_block(
    msg_id: int,
    inner: str,
    *,
    channel: str = "mock_channel",
    timestamp: str = "2026-01-01T00:00:00+00:00",
) -> str:
    return f"""
<div class="tgme_widget_message" data-post="{channel}/{msg_id}">
  {inner}
  <div class="tgme_widget_message_footer">
    <time datetime="{timestamp}"></time>
  </div>
</div>
"""


def _build_web_pages(e2e: E2EHarness) -> tuple[str, str]:
    e2e.web.add_file("web_p1.jpg", fx.jpeg_bytes((100, 80), (220, 10, 10)), "image/jpeg")
    e2e.web.add_file("web_p2.jpg", fx.jpeg_bytes((90, 90), (10, 10, 220)), "image/jpeg")
    e2e.web.add_file("web_voice.oga", fx.ogg_opus_bytes(), "audio/ogg")
    e2e.web.add_file("web_video.mp4", fx.mp4_bytes(), "video/mp4")

    p32 = _message_block(
        32,
        """
  <div class="tgme_widget_message_text js-message_text">Web <b>bold</b> <i>ital</i>
  <code>x=1</code> <span class="tg-spoiler">secret</span>
  <a href="https://ext.example/web">ext link</a>
  <a href="https://notes.example.com/posts/1">mirror</a> #webkeep
  <pre><code class="language-python">print("hi")</code></pre>
  <blockquote>quoted line</blockquote></div>
""",
        timestamp="2026-01-01T12:00:00+00:00",
    )
    p30 = _message_block(
        30,
        """
  <div class="tgme_widget_message_grouped_wrap">
    <a class="tgme_widget_message_photo_wrap" href="https://t.me/mock_channel/30"
       style="background-image:url('https://t.me/file/web_p1.jpg')"></a>
    <a class="tgme_widget_message_photo_wrap" href="https://t.me/mock_channel/31"
       style="background-image:url('https://t.me/file/web_p2.jpg')"></a>
  </div>
  <div class="tgme_widget_message_text js-message_text">Album <b>web</b></div>
""",
        timestamp="2026-01-01T11:00:00+00:00",
    )
    p29 = _message_block(
        29,
        """
  <audio class="tgme_widget_message_voice" src="https://t.me/file/web_voice.oga"></audio>
  <div class="tgme_widget_message_text js-message_text">Voice web</div>
""",
        timestamp="2026-01-01T10:00:00+00:00",
    )
    p28 = _message_block(
        28,
        """
  <video class="tgme_widget_message_video" src="https://t.me/file/web_video.mp4"></video>
  <div class="tgme_widget_message_text js-message_text">Video web</div>
""",
        timestamp="2026-01-01T09:00:00+00:00",
    )
    p27 = _message_block(
        27,
        """
  <div class="tgme_widget_message_document_wrap">
    <div class="tgme_widget_message_document_title">manual.pdf</div>
  </div>
  <div class="tgme_widget_message_text js-message_text">Doc web</div>
""",
        timestamp="2026-01-01T08:00:00+00:00",
    )
    p26 = _message_block(
        26,
        """
  <div class="message_media_not_supported_wrap">
    <div class="message_media_not_supported">Media is too big</div>
  </div>
""",
        timestamp="2026-01-01T07:00:00+00:00",
    )
    p25 = _message_block(
        25,
        '<div class="tgme_widget_message_text js-message_text">Skip web #nosync</div>',
        timestamp="2026-01-01T06:00:00+00:00",
    )
    p24 = _message_block(
        24,
        """
  <a class="tgme_widget_message_reply" href="https://t.me/mock_channel/21">
    <div class="tgme_widget_message_text">Parent oldest preview</div>
  </a>
  <div class="tgme_widget_message_text js-message_text">Reply web</div>
""",
        timestamp="2026-01-01T05:00:00+00:00",
    )
    p23 = _message_block(
        23,
        """
  <div class="tgme_widget_message_text js-message_text">Only own
  <a href="https://notes.example.com/posts/1">mirror link</a></div>
""",
        timestamp="2026-01-01T04:00:00+00:00",
    )
    page1 = "<html><body>" + "".join([p32, p30, p29, p28, p27, p26, p25, p24, p23]) + "</body></html>"

    p22 = _message_block(
        22,
        """
  <div class="tgme_widget_message_forwarded_from">
    <span class="tgme_widget_message_forwarded_from_name">Web Source</span>
  </div>
  <div class="tgme_widget_message_text js-message_text">Forwarded post</div>
""",
        timestamp="2025-12-31T12:00:00+00:00",
    )
    p21 = _message_block(
        21,
        """
  <div class="tgme_widget_message_text js-message_text">Parent oldest preview</div>
  <a class="tgme_widget_message_link_preview" href="https://preview.example/article"></a>
""",
        timestamp="2025-12-31T11:00:00+00:00",
    )
    page2 = "<html><body>" + p22 + p21 + "</body></html>"
    e2e.web.set_page(page1)
    e2e.web.set_page(page2, before="23")
    return page1, page2


def test_backfill_web_pagination_media_formatting_and_idempotency(
    e2e: E2EHarness, tmp_path: Path
) -> None:
    _page1, page2 = _build_web_pages(e2e)
    e2e.write_env(MAX_IMAGE_DIM="64", MAX_VIDEO_MB="0.05", MAX_AUDIO_MB="1")

    dry = e2e.run_cli(
        "backfill-web", "--dry-run", "--estimate-media", "--delay", "0"
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "Prepared 11 post(s)" in dry.stdout
    assert len(e2e.atoll.posts) == 0
    assert len(e2e.atoll.uploads) == 0
    assert "/s/mock_channel" in e2e.web.requests
    assert "/s/mock_channel?before=23" in e2e.web.requests

    result = e2e.run_cli("backfill-web", "--delay", "0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(e2e.atoll.posts) == 10, result.stdout
    assert len(e2e.atoll.uploads) == 4, [
        (u["filename"], u["content_type"]) for u in e2e.atoll.uploads
    ]

    fmt = e2e.post_with_content("Web **bold**")
    assert "*ital*" in fmt["content"]
    assert "`x=1`" in fmt["content"]
    assert "||secret||" in fmt["content"]
    assert "[ext link](https://ext.example/web)" in fmt["content"]
    assert "```python\nprint(\"hi\")\n```" in fmt["content"]
    assert "> quoted line" in fmt["content"]
    assert fmt["refs"] == [{"rel": "quote", "url": "https://ext.example/web"}]

    album = e2e.post_with_content("Album **web**")
    assert len(album["media"]) == 2
    assert all(
        e2e.upload_for_media_id(mid)["content_type"] == "image/webp" for mid in album["media"]
    )
    rows = {row["tg_msg_id"]: row for row in e2e.db_rows()}
    assert rows[30]["atoll_url"] == album["url"]
    assert rows[31]["atoll_url"] == album["url"]
    assert rows[30]["source"] == "backfill_web"

    voice = e2e.post_with_content("Voice web")
    up_voice = e2e.upload_for_media_id(voice["media"][0])
    assert up_voice["content_type"] == "audio/mpeg"
    assert up_voice["filename"].endswith(".mp3")

    video = e2e.post_with_content("Video web")
    up_video = e2e.upload_for_media_id(video["media"][0])
    assert up_video["content_type"] == "video/mp4"
    assert up_video["data"] == fx.mp4_bytes()

    doc = e2e.post_with_content("Doc web")
    assert doc["media"] == []
    assert "[Attachment (manual.pdf)](https://notes.example.com/posts/27)" in doc["content"]

    unsupported = e2e.post_with_content("View original post")
    assert "https://notes.example.com/posts/26" in unsupported["content"]

    assert not any("Skip web" in str(p["content"]) for p in e2e.atoll.posts)
    assert 25 not in rows

    parent = e2e.post_with_content("Parent oldest preview")
    assert parent["refs"] == [{"rel": "quote", "url": "https://preview.example/article"}]
    reply = e2e.post_with_content("Reply web")
    assert reply["refs"] == [{"rel": "reply", "url": parent["url"]}]

    own = e2e.post_with_content("Only own")
    assert own["refs"] == []

    forwarded = e2e.post_with_content("Forwarded post")
    assert forwarded["content"].startswith("*Forwarded from Web Source*")

    uploads_before = len(e2e.atoll.uploads)
    rerun = e2e.run_cli("backfill-web", "--delay", "0")
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert "skipped_exists" in rerun.stdout
    assert len(e2e.atoll.posts) == 10
    assert len(e2e.atoll.uploads) == uploads_before
    assert e2e.status_json()["synced_atoll_posts"] == 10

    # Editing a web post with --update-existing updates the existing Atoll post.
    e2e.web.set_page(page2.replace("Forwarded post", "Forwarded post edited"), before="23")
    edited = e2e.run_cli(
        "backfill-web",
        "--update-existing",
        "--min-id",
        "22",
        "--max-id",
        "22",
        "--delay",
        "0",
    )
    assert edited.returncode == 0, edited.stdout + edited.stderr
    assert "updated" in edited.stdout
    assert len(e2e.atoll.posts) == 10
    assert e2e.post_with_content("Forwarded post edited")["url"] == forwarded["url"]

    # Range and limit filters restrict what is considered for dry-run output.
    ranged = e2e.run_cli(
        "backfill-web", "--dry-run", "--min-id", "28", "--max-id", "30", "--delay", "0"
    )
    assert ranged.returncode == 0, ranged.stdout + ranged.stderr
    assert "Prepared 3 post(s)" in ranged.stdout
    limited = e2e.run_cli("backfill-web", "--dry-run", "--limit", "2", "--delay", "0")
    assert limited.returncode == 0, limited.stdout + limited.stderr
    assert "Prepared 2 post(s)" in limited.stdout
