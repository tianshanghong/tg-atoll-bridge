from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image

from tests.e2e import fixtures as fx
from tests.e2e.harness import E2EHarness, wait_until


def _private_update(
    update_id: int,
    msg_id: int,
    *,
    user_id: int,
    text: str | None = None,
    caption: str | None = None,
    entities: list[dict[str, Any]] | None = None,
    caption_entities: list[dict[str, Any]] | None = None,
    reply_to: int | None = None,
    **extra: Any,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": msg_id,
        "date": 1700000000 + msg_id,
        "chat": {"id": user_id, "type": "private"},
        "from": {"id": user_id, "is_bot": False, "first_name": "User"},
    }
    if caption is not None:
        msg["caption"] = caption
        if caption_entities:
            msg["caption_entities"] = caption_entities
    elif text is not None:
        msg["text"] = text
        if entities:
            msg["entities"] = entities
    if reply_to is not None:
        msg["reply_to_message"] = {"message_id": reply_to}
    msg.update(extra)
    return {"update_id": update_id, "message": msg}


def _sender_message(update_id: int, msg_id: int, text: str, *, user_id: int = 777) -> dict[str, Any]:
    return _private_update(update_id, msg_id, user_id=user_id, text=text)


def test_run_notifications_owner_dm_and_reply_loop(e2e: E2EHarness, tmp_path: Path) -> None:
    tg = e2e.telegram
    tg.add_file("dm_photo", "photos/dm.jpg", fx.jpeg_bytes((120, 80), (30, 160, 30)))

    e2e.atoll.notifications = [
        {
            "id": 1,
            "kind": "follow",
            "actor": {"domain": "old.example", "name": "Old"},
            "created_at": "2026-01-01T00:00:00Z",
        }
    ]
    e2e.write_env(
        OWNER_TELEGRAM_USER_ID="777",
        NOTIFY_POLL_SECONDS="1",
        ALBUM_DEBOUNCE_SECONDS="0.2",
        MAX_IMAGE_DIM="64",
        LOG_LEVEL="INFO",
    )
    bridge = e2e.start_run(name="notifications.log")
    try:
        wait_until(
            lambda: e2e.atoll.notification_polls >= 1
            and e2e.state_value("notifications_seeded") == "1",
            message="first-boot notification seeding",
        )
        assert tg.sent_messages == []

        # New batch arrives unsorted; delivery must be chronological and deduped.
        e2e.atoll.notifications = [
            {
                "id": 40,
                "kind": "outside_mention",
                "actor": {"domain": "eve.example", "name": "Eve"},
                "url": "https://blog.example/post",
                "created_at": "2026-01-02T04:00:00Z",
            },
            {
                "id": 30,
                "kind": "reaction",
                "actor": {"domain": "carol.example", "name": "Carol"},
                "reactors": [{"person": {"domain": "carol.example", "name": "Carol"}, "emoji": "🔥"}],
                "target": {"url": "https://mock.atoll.test/p/1", "content": "My note"},
                "created_at": "2026-01-02T03:00:00Z",
            },
            {
                "id": 20,
                "kind": "quote",
                "actor": {"domain": "alice.example", "name": "Alice"},
                "post": {"url": "https://alice.example/p/20", "content": "Quoted you"},
                "created_at": "2026-01-02T02:00:00Z",
            },
            {
                "id": 15,
                "kind": "mention",
                "actor": {"domain": "bob.example", "name": "Bob"},
                "post": {"url": "https://bob.example/p/15", "content": "Mentioned you"},
                "created_at": "2026-01-02T01:00:00Z",
            },
            {
                "id": 35,
                "kind": "follow",
                "actor": {"domain": "dave.example", "name": "Dave"},
                "created_at": "2026-01-02T03:30:00Z",
            },
            {
                "id": 1,
                "kind": "follow",
                "actor": {"domain": "old.example", "name": "Old"},
                "created_at": "2026-01-01T00:00:00Z",
            },
        ]
        wait_until(lambda: len(tg.sent_messages) >= 5, timeout=6.0, message="5 notification DMs")
        sent = tg.sent_messages
        assert [m["text"].split(" from ")[0] for m in sent[:5]] == [
            "📣 Mention",
            "🔁 Quote",
            "❤️ Reaction",
            "👤 New follower",
            "🌐 Outside mention",
        ]
        assert all(m["chat_id"] == 777 for m in sent[:5])
        assert all(m["link_preview"] == {"is_disabled": True} for m in sent[:5])
        assert "bob.example" in sent[0]["text"] and "https://bob.example/p/15" in sent[0]["text"]
        assert "↩️ Reply to this message" in sent[0]["text"]
        assert "alice.example" in sent[1]["text"] and "https://alice.example/p/20" in sent[1]["text"]
        assert "🔥 @carol.example" in sent[2]["text"]
        assert "On: My note" in sent[2]["text"]
        assert "↩️ Reply to this message" not in sent[2]["text"]
        assert "dave.example" in sent[3]["text"]
        assert "https://blog.example/post" in sent[4]["text"]
        assert "↩️ Reply to this message" in sent[4]["text"]
        assert [m["message_id"] for m in sent[:5]] == [5000, 5001, 5002, 5003, 5004]

        # Subsequent polls must not duplicate already-seen notifications.
        polls_now = e2e.atoll.notification_polls
        wait_until(
            lambda: e2e.atoll.notification_polls >= polls_now + 2,
            timeout=5.0,
            message="duplicate notification poll cycles",
        )
        assert len(tg.sent_messages) == 5

        # Same reaction ID with bumped created_at re-notifies.
        e2e.atoll.notifications[1] = {
            "id": 30,
            "kind": "reaction",
            "actor": {"domain": "carol.example", "name": "Carol"},
            "reactors": [
                {"person": {"domain": "carol.example", "name": "Carol"}, "emoji": "🔥"},
                {"person": {"domain": "cat.example", "name": "Cat"}, "emoji": "❤️"},
            ],
            "target": {"url": "https://mock.atoll.test/p/1", "content": "My note"},
            "created_at": "2026-01-02T05:00:00Z",
        }
        wait_until(lambda: len(tg.sent_messages) >= 6, timeout=5.0, message="reaction re-notify")
        assert "❤️ @cat.example" in tg.sent_messages[-1]["text"]

        # Private DM from a non-owner trying to reply must be ignored.
        tg.push_update(
            _private_update(
                2000,
                900,
                user_id=888,
                text="attacker reply",
                reply_to=5000,
            )
        )
        e2e.wait_state("last_update_id", "2000")
        assert len(e2e.atoll.posts) == 0
        assert len(tg.sent_messages) == 6

        # Owner /status and /help commands.
        tg.push_update(_sender_message(2001, 901, "/status"))
        wait_until(lambda: len(tg.sent_messages) >= 7, timeout=4.0, message="/status DM")
        status_dm = tg.sent_messages[-1]
        assert status_dm["chat_id"] == 777
        assert status_dm["text"].startswith("Bridge status:")
        assert "- Synced Atoll posts: 0" in status_dm["text"]
        assert "- Notifications sent: 7" in status_dm["text"]
        assert "- Reply targets tracked: 3" in status_dm["text"]
        e2e.wait_state("last_update_id", "2001")

        tg.push_update(_sender_message(2002, 902, "/help"))
        wait_until(lambda: len(tg.sent_messages) >= 8, timeout=4.0, message="/help DM")
        help_dm = tg.sent_messages[-1]
        assert "tg-atoll-bridge is active." in help_dm["text"]
        assert "Send /status" in help_dm["text"]
        e2e.wait_state("last_update_id", "2002")

        # Plain owner DM without reply target and reply to untracked DM are ignored.
        tg.push_update(_sender_message(2003, 903, "just chatting"))
        e2e.wait_state("last_update_id", "2003")
        assert len(tg.sent_messages) == 8
        tg.push_update(
            _private_update(2004, 904, user_id=777, text="reply nowhere", reply_to=4999)
        )
        e2e.wait_state("last_update_id", "2004")
        assert len(tg.sent_messages) == 8

        # Owner replies to tracked mention notification DM 5000.
        text = "Thanks Bob bold"
        ents = [fx.entity_for(text, "bold", "bold")]
        tg.push_update(
            _private_update(
                2005,
                905,
                user_id=777,
                text=text,
                entities=ents,
                reply_to=5000,
            )
        )
        wait_until(lambda: len(e2e.atoll.posts) >= 1, timeout=5.0, message="owner text reply")
        reply_post = e2e.atoll.posts[0]
        assert reply_post["content"] == "Thanks Bob **bold**"
        assert reply_post["refs"] == [{"rel": "reply", "url": "https://bob.example/p/15"}]
        assert "audience" not in reply_post["raw"]
        wait_until(lambda: len(tg.sent_messages) >= 9, timeout=4.0, message="reply confirmation")
        confirmation = tg.sent_messages[-1]
        assert "Replied on Atoll" in confirmation["text"]
        assert confirmation["reply_to_message_id"] == 905
        assert reply_post["url"] in confirmation["text"]
        e2e.wait_state("last_update_id", "2005")

        # Owner replies with a photo + formatted caption to tracked quote DM 5001.
        tg.push_update(
            _private_update(
                2006,
                906,
                user_id=777,
                caption="Photo reply",
                caption_entities=[fx.entity_for("Photo reply", "reply", "bold")],
                reply_to=5001,
                photo=[
                    {
                        "file_id": "dm_photo",
                        "file_unique_id": "u_dmphoto",
                        "width": 120,
                        "height": 80,
                        "file_size": 1000,
                    }
                ],
            )
        )
        wait_until(lambda: len(e2e.atoll.posts) >= 2, timeout=5.0, message="owner photo reply")
        photo_post = e2e.atoll.posts[1]
        assert photo_post["content"] == "Photo **reply**"
        assert photo_post["refs"] == [{"rel": "reply", "url": "https://alice.example/p/20"}]
        assert len(photo_post["media"]) == 1
        up = e2e.upload_for_media_id(photo_post["media"][0])
        assert up["content_type"] == "image/webp"
        with Image.open(io.BytesIO(up["data"])) as im:
            assert im.size == (64, 43)
        wait_until(lambda: len(tg.sent_messages) >= 10, timeout=4.0)
        assert tg.sent_messages[-1]["reply_to_message_id"] == 906
        e2e.wait_state("last_update_id", "2006")

        # Atoll failure while posting owner reply returns an error DM, bridge continues.
        e2e.atoll.fail_next_create(400, 1, "bad reply payload")
        tg.push_update(
            _private_update(
                2007,
                907,
                user_id=777,
                text="Will fail",
                reply_to=5004,
            )
        )
        wait_until(
            lambda: "Failed to reply on Atoll" in tg.sent_messages[-1]["text"],
            timeout=5.0,
            message="owner reply failure DM",
        )
        assert tg.sent_messages[-1]["reply_to_message_id"] == 907
        assert len(e2e.atoll.posts) == 2
        e2e.wait_state("last_update_id", "2007")

        # Next reply still works after failure.
        tg.push_update(
            _private_update(2008, 908, user_id=777, text="After failure", reply_to=5000)
        )
        wait_until(lambda: len(e2e.atoll.posts) >= 3, timeout=5.0, message="reply after failure")
        assert e2e.atoll.posts[2]["content"] == "After failure"
        e2e.wait_state("last_update_id", "2008")

        rc = bridge.stop()
        assert rc == 0, bridge.log_text()
        assert "Bridge stopped cleanly" in bridge.log_text()
    finally:
        if bridge.proc.poll() is None:
            bridge.proc.kill()
            bridge.proc.wait(timeout=5)

    stats = e2e.status_json()
    assert stats["synced_atoll_posts"] == 0
    assert stats["notified_events"] == 7
    assert stats["dm_reply_targets"] == 3
    assert stats["notifications_seeded"] == "1"
    assert stats["last_update_id"] == "2008"
