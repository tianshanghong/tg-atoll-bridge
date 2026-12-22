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
