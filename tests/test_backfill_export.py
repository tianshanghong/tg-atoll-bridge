import json
from pathlib import Path

from tg_atoll_bridge.backfill_export import load_export_history


def test_load_export_history_groups_albums_and_media(tmp_path: Path) -> None:
    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()
    p1 = photos_dir / "1.jpg"
    p2 = photos_dir / "2.jpg"
    p1.write_bytes(b"img1")
    p2.write_bytes(b"img2")

    voice = tmp_path / "voice.ogg"
    voice.write_bytes(b"OggS")
    doc = tmp_path / "paper.pdf"
    doc.write_bytes(b"%PDF")

    export = {
        "name": "Example",
        "messages": [
            {"id": 1, "type": "service", "action": "create_channel"},
            {
                "id": 2,
                "type": "message",
                "date_unixtime": "1700000000",
                "text": "Album start",
                "text_entities": [{"type": "plain", "text": "Album "}, {"type": "bold", "text": "start"}],
                "photo": "photos/1.jpg",
            },
            {
                "id": 3,
                "type": "message",
                "date_unixtime": "1700000000",
                "text": "",
                "photo": "photos/2.jpg",
            },
            {
                "id": 4,
                "type": "message",
                "date_unixtime": "1700000100",
                "reply_to_message_id": 2,
                "media_type": "voice_message",
                "mime_type": "audio/ogg",
                "file": "voice.ogg",
                "text": "",
            },
            {
                "id": 5,
                "type": "message",
                "date_unixtime": "1700000200",
                "file": "paper.pdf",
                "file_name": "paper.pdf",
                "mime_type": "application/pdf",
                "text": "See file",
            },
        ],
    }
    json_path = tmp_path / "result.json"
    json_path.write_text(json.dumps(export), encoding="utf-8")

    posts = load_export_history(json_path)
    assert len(posts) == 3

    album = posts[0]
    assert album.msg_ids == [2, 3]
    assert album.primary_msg_id == 2
    assert album.markdown == "Album **start**"
    assert len(album.media) == 2
    assert album.media[0].local_path == p1
    assert album.media[1].local_path == p2

    vpost = posts[1]
    assert vpost.reply_to_msg_id == 2
    assert vpost.media[0].kind == "voice"
    assert vpost.media[0].local_path == voice

    dpost = posts[2]
    assert dpost.media[0].kind == "document"
    assert dpost.media[0].filename == "paper.pdf"


def test_load_export_history_quotes_internal_links_polls_and_locations(tmp_path: Path) -> None:
    export = {
        "name": "Example",
        "messages": [
            {
                "id": 10,
                "type": "message",
                "date_unixtime": "1700001000",
                "reply_to_message_id": 2,
                "reply_to_quote": {"text": "Quoted excerpt"},
                "text_entities": [
                    {"type": "plain", "text": "Ref "},
                    {"type": "text_link", "text": "post 2", "href": "https://t.me/my_channel/2"},
                ],
            },
            {
                "id": 11,
                "type": "message",
                "date_unixtime": "1700001100",
                "text": "",
                "poll": {
                    "question": "Lunch?",
                    "answers": [{"text": "Ramen"}, {"text": "Tacos"}],
                },
            },
            {
                "id": 12,
                "type": "message",
                "date_unixtime": "1700001200",
                "text": "",
                "place_name": "Cafe",
                "address": "1 Main St",
                "location_information": {"latitude": 40.71, "longitude": -74.0},
            },
        ],
    }
    json_path = tmp_path / "result.json"
    json_path.write_text(json.dumps(export), encoding="utf-8")

    posts = load_export_history(
        json_path,
        own_domains={"notes.example.com"},
        channel_username="my_channel",
        mirror_base_url="https://notes.example.com",
    )
    p10, p11, p12 = posts
    assert p10.reply_quote_markdown == "Quoted excerpt"
    assert p10.internal_quote_links == [("https://t.me/my_channel/2", 2)]
    assert p10.quote_url is None

    assert p11.markdown == "**Poll:** Lunch?\n\n- Ramen\n- Tacos"
    assert "**Location:** Cafe" in p12.markdown
    assert "1 Main St" in p12.markdown
    assert "40.71, -74.0" in p12.markdown


def test_load_export_history_allows_own_atoll_post_quote_but_skips_mirror(tmp_path: Path) -> None:
    export = {
        "messages": [
            {
                "id": 20,
                "type": "message",
                "date_unixtime": "1700002000",
                "text": "Own https://atoll.example.com/posts/note_9",
            },
            {
                "id": 21,
                "type": "message",
                "date_unixtime": "1700002100",
                "text": "Mirror https://notes.example.com/posts/99",
            },
        ]
    }
    json_path = tmp_path / "own_quote.json"
    json_path.write_text(json.dumps(export), encoding="utf-8")

    posts = load_export_history(
        json_path,
        own_domains={"atoll.example.com", "notes.example.com"},
        channel_username="my_channel",
        mirror_base_url="https://notes.example.com",
        atoll_base_url="https://atoll.example.com",
    )
    assert [p.quote_url for p in posts] == [
        "https://atoll.example.com/posts/note_9",
        None,
    ]
