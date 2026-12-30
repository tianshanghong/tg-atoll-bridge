from __future__ import annotations

from pathlib import Path

from tg_atoll_bridge.config import Config
from tg_atoll_bridge.telegram import parse_telegram_message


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


def test_parse_rich_message_youtube_and_ordered_list() -> None:
    cfg = _cfg()
    yt_url = "https://www.youtube.com/watch?v=JWerib66mrQ"
    msg = {
        "message_id": 464,
        "date": 1798668867,
        "rich_message": {
            "blocks": [
                {
                    "type": "paragraph",
                    "text": {"type": "url", "text": yt_url, "url": yt_url},
                },
                {
                    "type": "list",
                    "items": [
                        {
                            "label": "1.",
                            "type": "1",
                            "value": 1,
                            "blocks": [
                                {
                                    "type": "paragraph",
                                    "text": "Writing code is the general primitive.",
                                }
                            ],
                        },
                        {
                            "label": "2.",
                            "type": "1",
                            "value": 2,
                            "blocks": [
                                {
                                    "type": "paragraph",
                                    "text": "Thinking speed is coding speed.",
                                }
                            ],
                        },
                        {
                            "label": "3.",
                            "type": "1",
                            "value": 3,
                            "blocks": [
                                {
                                    "type": "paragraph",
                                    "text": "Most task-specific code is disposable.",
                                }
                            ],
                        },
                    ],
                },
            ]
        },
    }

    post = parse_telegram_message(msg, cfg)
    assert post.markdown == (
        f"{yt_url}\n\n"
        "1. Writing code is the general primitive.\n"
        "2. Thinking speed is coding speed.\n"
        "3. Most task-specific code is disposable."
    )
    assert post.quote_url == yt_url

    disabled = parse_telegram_message(
        {**msg, "link_preview_options": {"is_disabled": True}},
        cfg,
    )
    assert disabled.quote_url is None

    custom = parse_telegram_message(
        {**msg, "link_preview_options": {"url": "https://chosen.example/video"}},
        cfg,
    )
    assert custom.quote_url == "https://chosen.example/video"


def test_parse_rich_message_nested_and_checkbox_lists() -> None:
    cfg = _cfg()
    msg = {
        "message_id": 465,
        "date": 1798669000,
        "rich_message": {
            "blocks": [
                {
                    "type": "list",
                    "items": [
                        {
                            "label": "•",
                            "blocks": [
                                {"type": "paragraph", "text": "Parent item"},
                                {
                                    "type": "list",
                                    "items": [
                                        {
                                            "label": "•",
                                            "blocks": [
                                                {"type": "paragraph", "text": "Nested child"}
                                            ],
                                        }
                                    ],
                                },
                            ],
                        },
                        {
                            "label": "",
                            "has_checkbox": True,
                            "is_checked": True,
                            "blocks": [{"type": "paragraph", "text": "Done task"}],
                        },
                        {
                            "label": "",
                            "has_checkbox": True,
                            "is_checked": False,
                            "blocks": [{"type": "paragraph", "text": "Pending task"}],
                        },
                    ],
                }
            ]
        },
    }
    post = parse_telegram_message(msg, cfg)
    assert "- Parent item\n  - Nested child" in post.markdown
    assert "- [x] Done task" in post.markdown
    assert "- [ ] Pending task" in post.markdown


def test_parse_rich_text_inline_formatting_mentions_and_hashtags() -> None:
    cfg = _cfg()
    msg = {
        "message_id": 466,
        "date": 1798669100,
        "rich_message": {
            "blocks": [
                {
                    "type": "paragraph",
                    "text": [
                        {"type": "bold", "text": "Bold "},
                        {"type": "italic", "text": "Ital"},
                        " ",
                        {"type": "strikethrough", "text": "Old"},
                        " ",
                        {"type": "spoiler", "text": "Secret"},
                        " ",
                        {"type": "code", "text": "`x`"},
                        " ",
                        {"type": "custom_emoji", "custom_emoji_id": "1", "alternative_text": "🚀"},
                        " ",
                        {"type": "mathematical_expression", "expression": "a^2"},
                        " ",
                        {"type": "url", "text": "@alice.example", "url": "https://alice.example/"},
                        " ",
                        {"type": "url", "text": "https://ext.example/a", "url": "https://ext.example/a"},
                        " ",
                        {"type": "url", "text": "old", "url": "https://notes.example.com/posts/12"},
                        " ",
                        {"type": "mention", "text": "@bob", "username": "bob"},
                        " ",
                        {"type": "underline", "text": "Under"},
                        " ",
                        {"type": "marked", "text": "Mark"},
                        " ",
                        {"type": "date_time", "text": "Today", "unix_time": 1798669100},
                        " ",
                        {"type": "text_mention", "text": "Carol", "user": {"id": 9}},
                        " ",
                        {"type": "future_entity", "text": "Fallback"},
                        " ",
                        {"type": "hashtag", "text": "#NoSync", "hashtag": "NoSync"},
                    ],
                }
            ]
        },
    }
    post = parse_telegram_message(msg, cfg)
    assert "**Bold**" in post.markdown
    assert "*Ital*" in post.markdown
    assert "~~Old~~" in post.markdown
    assert "||Secret||" in post.markdown
    assert "`` `x` ``" in post.markdown
    assert "🚀" in post.markdown
    assert "$a^2$" in post.markdown
    assert "@alice.example" in post.markdown
    assert "https://alice.example/" not in post.markdown
    assert "https://ext.example/a" in post.markdown
    assert "[old](https://notes.example.com/posts/12)" in post.markdown
    assert "@bob Under Mark Today Carol Fallback #NoSync" in post.markdown
    assert post.quote_url == "https://ext.example/a"
    assert post.internal_quote_links == [("https://notes.example.com/posts/12", 12)]
    assert "#nosync" in post.raw_hashtags


def test_parse_rich_message_all_block_types_and_media() -> None:
    cfg = _cfg()
    msg = {
        "message_id": 467,
        "date": 1798669200,
        "rich_message": {
            "blocks": [
                {"type": "heading", "size": 2, "text": "Heading"},
                {"type": "pre", "language": "md", "text": "```\ncode\n```"},
                {"type": "divider"},
                {
                    "type": "blockquote",
                    "blocks": [{"type": "paragraph", "text": "Quoted line"}],
                    "credit": "Author",
                },
                {
                    "type": "expandable_blockquote",
                    "blocks": [{"type": "paragraph", "text": "More quote"}],
                },
                {"type": "pullquote", "text": "Big quote", "credit": "Someone"},
                {
                    "type": "table",
                    "cells": [
                        [
                            {"text": "Col A", "is_header": True},
                            {"text": "Col|B", "is_header": True},
                        ],
                        [{"text": "1"}, {"text": "2"}],
                    ],
                    "caption": "Table cap",
                },
                {
                    "type": "details",
                    "summary": "Show more",
                    "blocks": [{"type": "paragraph", "text": "Hidden detail"}],
                },
                {"type": "mathematical_expression", "expression": "E = mc^2"},
                {"type": "anchor", "name": "sec-1"},
                {"type": "buttons", "buttons": [{"text": "Ignored"}]},
                {"type": "thinking", "text": "Ignored"},
                {
                    "type": "map",
                    "location": {"latitude": 37.77, "longitude": -122.42},
                    "caption": {"text": "SF"},
                },
                {
                    "type": "collage",
                    "blocks": [
                        {
                            "type": "photo",
                            "photo": [{"file_id": "p1", "file_unique_id": "up1", "width": 100, "height": 80}],
                            "caption": {"text": "Photo cap", "credit": "Cam"},
                        },
                        {
                            "type": "video",
                            "video": {"file_id": "v1", "file_unique_id": "uv1", "file_name": "clip.mp4"},
                        },
                    ],
                },
                {
                    "type": "slideshow",
                    "blocks": [
                        {
                            "type": "animation",
                            "animation": {"file_id": "a1", "file_unique_id": "ua1", "file_name": "g.mp4"},
                        },
                        {
                            "type": "audio",
                            "audio": {"file_id": "au1", "file_unique_id": "uau1", "title": "Song"},
                        },
                        {
                            "type": "voice_note",
                            "voice_note": {"file_id": "vo1", "file_unique_id": "uvo1"},
                        },
                        {
                            "type": "document",
                            "document": {"file_id": "d1", "file_unique_id": "ud1", "file_name": "doc.pdf"},
                        },
                    ],
                },
                {"type": "footer", "text": "The end"},
            ]
        },
    }
    post = parse_telegram_message(msg, cfg)
    assert "## Heading" in post.markdown
    assert "````md\n```\ncode\n```\n````" in post.markdown
    assert "\n---\n" in post.markdown
    assert "> Quoted line\n> — Author" in post.markdown
    assert "> More quote" in post.markdown
    assert "> Big quote\n> — Someone" in post.markdown
    assert "| Col A | Col\\|B |\n| --- | --- |\n| 1 | 2 |" in post.markdown
    assert "Table cap" in post.markdown
    assert "**Show more**\n\nHidden detail" in post.markdown
    assert "$$\nE = mc^2\n$$" in post.markdown
    assert "Ignored" not in post.markdown
    assert "openstreetmap.org" in post.markdown and "SF" in post.markdown
    assert "Photo cap — Cam" in post.markdown
    assert "The end" in post.markdown
    assert [m.kind for m in post.media] == [
        "photo",
        "video",
        "animation",
        "audio",
        "voice",
        "document",
    ]
    assert post.media[0].alt == "Photo cap — Cam"


def test_parse_checklist_message() -> None:
    cfg = _cfg()
    msg = {
        "message_id": 468,
        "date": 1798669300,
        "checklist": {
            "title": "Weekend #todo",
            "title_entities": [{"type": "bold", "offset": 0, "length": 7}],
            "tasks": [
                {
                    "id": 1,
                    "text": "Read https://blog.example/post",
                    "text_entities": [],
                    "completion_date": 0,
                },
                {
                    "id": 2,
                    "text": "Check https://t.me/my_channel/10",
                    "text_entities": [],
                    "completion_date": 1798669350,
                },
            ],
        },
    }
    post = parse_telegram_message(msg, cfg)
    assert "**Weekend** #todo" in post.markdown
    assert "- [ ] Read https://blog.example/post" in post.markdown
    assert "- [x] Check https://t.me/my_channel/10" in post.markdown
    assert post.quote_url == "https://blog.example/post"
    assert post.internal_quote_links == [("https://t.me/my_channel/10", 10)]
    assert "#todo" in post.raw_hashtags
