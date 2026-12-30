from pathlib import Path

from tg_atoll_bridge.config import Config
from tg_atoll_bridge.telegram import merge_album_posts, parse_telegram_message


def _cfg() -> Config:
    return Config(
        atoll_base_url="https://atoll.example.com",
        atoll_token="tok",
        telegram_bot_token="123:abc",
        telegram_channel_username="my_channel",
        telegram_channel_id=-1001,
        owner_telegram_user_id=777,
        public_mirror_base_url="https://notes.example.com",
        data_dir=Path("/tmp/tg-atoll-test"),
    )


def _utf16_offset_len(full: str, target: str) -> tuple[int, int]:
    prefix = full.split(target, 1)[0]
    return len(prefix.encode("utf-16-le")) // 2, len(target.encode("utf-16-le")) // 2


def test_parse_partial_quote_and_internal_links() -> None:
    cfg = _cfg()
    q_text = "你好 quoted text"
    off_b, len_b = _utf16_offset_len(q_text, "quoted")
    msg = {
        "message_id": 200,
        "date": 1700000000,
        "text": "My reply with https://t.me/my_channel/10 and https://notes.example.com/posts/11",
        "reply_to_message": {"message_id": 10},
        "quote": {
            "text": q_text,
            "entities": [{"type": "bold", "offset": off_b, "length": len_b}],
        },
    }
    post = parse_telegram_message(msg, cfg)
    assert post.reply_to_msg_id == 10
    assert post.reply_quote_markdown == "你好 **quoted** text"
    assert post.quote_url is None
    assert post.internal_quote_links == [
        ("https://t.me/my_channel/10", 10),
        ("https://notes.example.com/posts/11", 11),
    ]


def test_parse_external_reply_and_custom_link_preview() -> None:
    cfg = _cfg()
    own_ext = parse_telegram_message(
        {
            "message_id": 201,
            "date": 1700000000,
            "text": "Following up",
            "external_reply": {"chat": {"username": "my_channel"}, "message_id": 42},
        },
        cfg,
    )
    assert own_ext.reply_to_msg_id == 42
    assert own_ext.quote_url is None

    other_ext = parse_telegram_message(
        {
            "message_id": 202,
            "date": 1700000000,
            "text": "Great point",
            "external_reply": {
                "origin": {"type": "channel", "chat": {"username": "other_ch"}, "message_id": 7}
            },
        },
        cfg,
    )
    assert other_ext.reply_to_msg_id is None
    assert other_ext.quote_url == "https://t.me/other_ch/7"

    custom_preview = parse_telegram_message(
        {
            "message_id": 203,
            "date": 1700000000,
            "text": "Worth reading",
            "link_preview_options": {"url": "https://article.example/post"},
        },
        cfg,
    )
    assert custom_preview.quote_url == "https://article.example/post"

    disabled_preview = parse_telegram_message(
        {
            "message_id": 204,
            "date": 1700000000,
            "text": "No preview",
            "link_preview_options": {"is_disabled": True, "url": "https://article.example/post"},
            "external_reply": {"chat": {"username": "other_ch"}, "message_id": 7},
        },
        cfg,
    )
    assert disabled_preview.quote_url is None


def test_parse_preview_priority_and_own_atoll_post_quote() -> None:
    cfg = _cfg()
    second_preview = parse_telegram_message(
        {
            "message_id": 205,
            "date": 1700000000,
            "text": "First https://first.example then https://second.example",
            "link_preview_options": {"url": "https://second.example"},
        },
        cfg,
    )
    assert second_preview.quote_url == "https://second.example"

    ext_over_body = parse_telegram_message(
        {
            "message_id": 206,
            "date": 1700000000,
            "text": "See https://body.example",
            "external_reply": {"chat": {"username": "other_ch"}, "message_id": 7},
        },
        cfg,
    )
    assert ext_over_body.quote_url == "https://t.me/other_ch/7"

    preview_over_ext = parse_telegram_message(
        {
            "message_id": 207,
            "date": 1700000000,
            "text": "See https://body.example",
            "link_preview_options": {"url": "https://chosen.example"},
            "external_reply": {"chat": {"username": "other_ch"}, "message_id": 7},
        },
        cfg,
    )
    assert preview_over_ext.quote_url == "https://chosen.example"

    own_atoll = parse_telegram_message(
        {
            "message_id": 208,
            "date": 1700000000,
            "text": "Follow up on https://atoll.example.com/posts/note_1",
        },
        cfg,
    )
    assert own_atoll.quote_url == "https://atoll.example.com/posts/note_1"

    own_atoll_disabled = parse_telegram_message(
        {
            "message_id": 209,
            "date": 1700000000,
            "text": "Follow up on https://atoll.example.com/posts/note_1",
            "link_preview_options": {"is_disabled": True},
        },
        cfg,
    )
    assert own_atoll_disabled.quote_url is None

    own_home = parse_telegram_message(
        {
            "message_id": 212,
            "date": 1700000000,
            "text": "Home https://atoll.example.com/",
        },
        cfg,
    )
    assert own_home.quote_url is None

    unmapped_mirror = parse_telegram_message(
        {
            "message_id": 213,
            "date": 1700000000,
            "text": "Mirror https://notes.example.com/posts/99",
        },
        cfg,
    )
    assert unmapped_mirror.quote_url is None


def test_parse_forward_origin_urls_and_self_forward() -> None:
    cfg = _cfg()
    ext_fwd = parse_telegram_message(
        {
            "message_id": 210,
            "date": 1700000000,
            "text": "Repost",
            "forward_origin": {
                "type": "channel",
                "chat": {"title": "News", "username": "news_ch"},
                "message_id": 88,
            },
        },
        cfg,
    )
    assert ext_fwd.forwarded_from == "News"
    assert ext_fwd.forwarded_from_url == "https://t.me/news_ch/88"
    assert ext_fwd.forwarded_from_msg_id is None

    self_fwd = parse_telegram_message(
        {
            "message_id": 211,
            "date": 1700000000,
            "text": "Bump",
            "forward_from_chat": {"title": "My Channel", "username": "my_channel"},
            "forward_from_message_id": 15,
        },
        cfg,
    )
    assert self_fwd.forwarded_from == "My Channel"
    assert self_fwd.forwarded_from_url == "https://t.me/my_channel/15"
    assert self_fwd.forwarded_from_msg_id == 15


def test_parse_poll_options_venue_contact_and_audio_alt() -> None:
    cfg = _cfg()
    poll_post = parse_telegram_message(
        {
            "message_id": 220,
            "date": 1700000000,
            "poll": {
                "question": "Pick one?",
                "options": [{"text": "Alpha"}, {"text": "Beta"}],
            },
        },
        cfg,
    )
    assert poll_post.markdown == "**Poll:** Pick one?\n\n- Alpha\n- Beta"

    venue_post = parse_telegram_message(
        {
            "message_id": 221,
            "date": 1700000000,
            "venue": {
                "title": "Blue Bottle",
                "address": "123 Market St",
                "location": {"latitude": 37.77, "longitude": -122.42},
            },
        },
        cfg,
    )
    assert "**Location:** Blue Bottle" in venue_post.markdown
    assert "123 Market St" in venue_post.markdown
    assert "37.77, -122.42" in venue_post.markdown
    assert "openstreetmap.org" in venue_post.markdown

    loc_post = parse_telegram_message(
        {
            "message_id": 222,
            "date": 1700000000,
            "location": {"latitude": 1.25, "longitude": 2.5},
        },
        cfg,
    )
    assert "`1.25, 2.5`" in loc_post.markdown
    assert "openstreetmap.org" in loc_post.markdown

    contact_post = parse_telegram_message(
        {
            "message_id": 223,
            "date": 1700000000,
            "contact": {"first_name": "Alice", "last_name": "Smith", "phone_number": "+15550009999"},
        },
        cfg,
    )
    assert contact_post.markdown == "**Contact:** Alice Smith"
    assert "5550009999" not in contact_post.markdown

    audio_post = parse_telegram_message(
        {
            "message_id": 224,
            "date": 1700000000,
            "audio": {
                "file_id": "a1",
                "file_unique_id": "ua1",
                "performer": "Artist",
                "title": "Track",
                "file_name": "track.mp3",
            },
        },
        cfg,
    )
    assert audio_post.media[0].alt == "Artist - Track"


def test_merge_album_posts_preserves_quote_and_forward_refs() -> None:
    cfg = _cfg()
    p1 = parse_telegram_message(
        {
            "message_id": 300,
            "date": 1700000000,
            "media_group_id": "g1",
            "caption": "Album ref https://t.me/my_channel/10",
            "photo": [{"file_id": "f1", "width": 100, "height": 100}],
            "quote": {"text": "Quoted snippet"},
            "forward_origin": {
                "type": "channel",
                "chat": {"title": "My Channel", "username": "my_channel"},
                "message_id": 9,
            },
        },
        cfg,
    )
    p2 = parse_telegram_message(
        {
            "message_id": 301,
            "date": 1700000000,
            "media_group_id": "g1",
            "caption": "https://t.me/my_channel/10 https://t.me/my_channel/11",
            "photo": [{"file_id": "f2", "width": 100, "height": 100}],
        },
        cfg,
    )
    merged = merge_album_posts([p2, p1])
    assert merged.reply_quote_markdown == "Quoted snippet"
    assert merged.forwarded_from_url == "https://t.me/my_channel/9"
    assert merged.forwarded_from_msg_id == 9
    assert merged.internal_quote_links == [
        ("https://t.me/my_channel/10", 10),
        ("https://t.me/my_channel/11", 11),
    ]


async def test_bot_token_redaction_in_errors_and_logging() -> None:
    import logging

    import httpx
    import pytest
    import respx

    from tg_atoll_bridge.cli import _setup_logging
    from tg_atoll_bridge.telegram import TelegramClient, TelegramError, redact_bot_token

    token = "123456:ABCdef-99_xyz"
    assert (
        redact_bot_token(f"https://api.telegram.org/bot{token}/getMe")
        == "https://api.telegram.org/bot<REDACTED>/getMe"
    )
    assert (
        redact_bot_token(f"https://api.telegram.org/file/bot{token}/photos/a.jpg")
        == "https://api.telegram.org/file/bot<REDACTED>/photos/a.jpg"
    )

    with respx.mock:
        respx.post(f"https://api.telegram.org/bot{token}/getMe").mock(
            side_effect=httpx.ConnectError(
                f"Failed to connect to https://api.telegram.org/bot{token}/getMe"
            )
        )
        respx.get(f"https://api.telegram.org/file/bot{token}/photos/a.jpg").mock(
            return_value=httpx.Response(500)
        )
        async with TelegramClient(token) as client:
            with pytest.raises(TelegramError) as exc_call:
                await client.get_me()
            assert token not in str(exc_call.value)
            assert "<REDACTED>" in str(exc_call.value)

            with pytest.raises(TelegramError) as exc_dl:
                await client.download_file("photos/a.jpg")
            assert token not in str(exc_dl.value)
            assert "<REDACTED>" in str(exc_dl.value)

        respx.post(f"https://api.telegram.org/bot{token}/getMe").mock(
            side_effect=httpx.ReadTimeout("")
        )
        async with TelegramClient(token) as client:
            with pytest.raises(TelegramError) as exc_to:
                await client.get_me()
            assert str(exc_to.value) == "Telegram API getMe failed: ReadTimeout"

    _setup_logging("INFO")
    assert logging.getLogger("httpx").level >= logging.WARNING
    assert logging.getLogger("httpcore").level >= logging.WARNING

    root = logging.getLogger()
    record = logging.LogRecord(
        name="test.redact",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Request failed for https://api.telegram.org/bot%s/getMe",
        args=(token,),
        exc_info=None,
    )
    filters = [f for h in root.handlers for f in h.filters]
    assert filters, "expected redacting filter attached to root handlers"
    for flt in filters:
        flt.filter(record)
    rendered = record.getMessage()
    assert token not in rendered
    assert "<REDACTED>" in rendered
