from pathlib import Path
from typing import Any

from tg_atoll_bridge.notifications import NotificationRelay, format_notification_dm
from tg_atoll_bridge.store import Store


class _FakeAtollNotifs:
    def __init__(self, batches: list[list[dict[str, Any]]]) -> None:
        self._batches = batches
        self._idx = 0

    async def notifications_list(self, *, before: str = "", limit: int = 50) -> dict[str, Any]:
        items = self._batches[min(self._idx, len(self._batches) - 1)]
        self._idx += 1
        return {"notifications": items}


class _FakeTelegramDM:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        self.sent.append((chat_id, text))
        return {"message_id": 800 + len(self.sent)}


def test_format_notification_dm_covers_all_kinds() -> None:
    reply_txt, reply_url = format_notification_dm(
        {
            "kind": "reply",
            "actor": {"name": "Alice", "domain": "alice.example"},
            "post": {"url": "https://alice.example/p/1", "content": "Hello"},
        }
    )
    assert "Reply" in reply_txt and "alice.example" in reply_txt and reply_url == "https://alice.example/p/1"

    quote_txt, quote_url = format_notification_dm(
        {"kind": "quote", "actor": {"domain": "b.example"}, "post": {"url": "https://b.example/q/1"}}
    )
    assert "Quote" in quote_txt and quote_url == "https://b.example/q/1"

    men_txt, men_url = format_notification_dm(
        {"kind": "mention", "actor": {"domain": "c.example"}, "post": {"url": "https://c.example/m/1"}}
    )
    assert "Mention" in men_txt and men_url == "https://c.example/m/1"

    out_txt, out_url = format_notification_dm(
        {"kind": "outside_mention", "actor": {"domain": "blog.example"}, "url": "https://blog.example/post"}
    )
    assert "Outside mention" in out_txt and out_url == "https://blog.example/post"

    react_txt, react_url = format_notification_dm(
        {
            "kind": "reaction",
            "actor": {"domain": "d.example"},
            "reactors": [{"domain": "d.example", "emoji": "🔥"}],
            "target": {"url": "https://atoll.example.com/p/1", "content": "Target"},
        }
    )
    assert "Reaction" in react_txt and "🔥 @d.example" in react_txt and react_url is None

    follow_txt, follow_url = format_notification_dm({"kind": "follow", "actor": {"domain": "e.example"}})
    assert "New follower" in follow_txt and follow_url is None

    invite_txt, invite_url = format_notification_dm(
        {"kind": "invite", "actor": {"domain": "f.example"}, "group": {"name": "Builders"}}
    )
    assert "Group invite" in invite_txt and "Builders" in invite_txt and invite_url is None

    moved_txt, moved_url = format_notification_dm(
        {"kind": "moved", "actor": {"domain": "old.example"}, "moved_to": "new.example"}
    )
    assert "new.example" in moved_txt and moved_url is None


def test_format_notification_dm_nested_reactors_private_overflow_excerpt_and_group_url() -> None:
    long_content = (
        "Intro text " * 7
        + "check out [example/tg-atoll-bridge](https://github.com/example/tg-atoll-bridge) for more details"
    )
    react_txt, react_url = format_notification_dm(
        {
            "kind": "reaction",
            "actor": {"name": "Alice", "domain": "alice.example"},
            "reactors": [
                {"emoji": "👍", "person": {"name": "Alice", "domain": "alice.example"}},
                {"emoji": "❤️", "person": {"name": "Bob", "domain": "bob.example"}, "private": True},
                {"emoji": "🎉", "person": {"domain": "c.example"}},
                {"emoji": "🔥", "person": {"name": "Dan"}},
                {"emoji": "✨", "person": {"domain": "e.example"}},
                {"emoji": "👏", "person": {"domain": "f.example"}},
                {"emoji": "💯", "person": {"domain": "g.example"}},
            ],
            "target": {"url": "https://atoll.example.com/p/42", "content": long_content},
        }
    )
    assert react_url is None
    assert "👍 @alice.example" in react_txt
    assert "@?" not in react_txt
    assert "❤️ @bob.example (private)" in react_txt
    assert "🔥 Dan" in react_txt
    assert "+1 more" in react_txt
    on_line = next(line for line in react_txt.splitlines() if line.startswith("On: "))
    assert "https://github.com/example/tg-atoll-bridge" not in on_line
    assert "example/tg-atoll-bridge" in on_line
    assert on_line.endswith("…")
    assert len(on_line.removeprefix("On: ")) <= 120

    # Remote group notification with empty name falls back to group URL.
    group_txt, group_url = format_notification_dm(
        {
            "kind": "invite",
            "actor": {"domain": "owner.example"},
            "group": {"url": "https://owner.example/groups/builders", "name": ""},
        }
    )
    assert group_url is None
    assert "Group: https://owner.example/groups/builders" in group_txt

    # Outside mention includes target post URL when present.
    out_txt, out_url = format_notification_dm(
        {
            "kind": "outside_mention",
            "actor": {"domain": "blog.example"},
            "url": "https://blog.example/post",
            "target": {"url": "https://atoll.example.com/p/7"},
        }
    )
    assert out_url == "https://blog.example/post"
    assert "On: https://atoll.example.com/p/7" in out_txt

    # Mention inside a group puts group metadata under post.group instead of top-level group.
    grp_men_txt, grp_men_url = format_notification_dm(
        {
            "kind": "mention",
            "actor": {"domain": "alice.example"},
            "post": {
                "url": "https://alice.example/posts/m1",
                "content": "Hi there",
                "group": {"url": "https://owner.example/groups/builders", "name": "Builders"},
            },
        }
    )
    assert grp_men_url == "https://alice.example/posts/m1"
    assert "Group: Builders (https://owner.example/groups/builders)" in grp_men_txt


async def test_notification_relay_seed_renotify_and_register_targets(tmp_path: Path) -> None:
    batches = [
        [{"id": 1, "kind": "follow", "actor": {"domain": "old.example"}, "created_at": "2026-01-01T00:00:00Z"}],
        [
            {
                "id": 2,
                "kind": "reply",
                "actor": {"domain": "alice.example", "name": "Alice"},
                "post": {"url": "https://alice.example/p/9", "content": "Nice!"},
                "created_at": "2026-01-02T00:00:00Z",
            },
            {
                "id": 10,
                "kind": "reaction",
                "actor": {"domain": "bob.example"},
                "reactors": [{"person": {"domain": "bob.example"}, "emoji": "👍"}],
                "target": {"url": "https://atoll.example.com/p/1", "content": "Note"},
                "created_at": "2026-01-02T00:01:00Z",
            },
        ],
        [
            {
                "id": 10,
                "kind": "reaction",
                "actor": {"domain": "bob.example"},
                "reactors": [
                    {"person": {"domain": "bob.example"}, "emoji": "👍"},
                    {"person": {"domain": "cat.example"}, "emoji": "❤️"},
                ],
                "target": {"url": "https://atoll.example.com/p/1", "content": "Note"},
                "created_at": "2026-01-03T00:00:00Z",
            }
        ],
    ]
    tg = _FakeTelegramDM()
    atoll = _FakeAtollNotifs(batches)

    with Store(tmp_path / "bridge.db") as store:
        relay = NotificationRelay(owner_user_id=777, store=store, atoll=atoll, telegram=tg)  # type: ignore[arg-type]
        assert await relay.poll_once() == 0
        assert tg.sent == []

        assert await relay.poll_once() == 2
        assert tg.sent[0][0] == 777 and "alice.example" in tg.sent[0][1]
        assert tg.sent[1][0] == 777 and "👍 @bob.example" in tg.sent[1][1]
        # DM 801 corresponds to reply notification (index 0, oldest first)
        target = store.lookup_dm_reply_target(801)
        assert target is not None and target.target_atoll_url == "https://alice.example/p/9"
        # Reaction is not replyable
        assert store.lookup_dm_reply_target(802) is None

        # Same reaction ID with newer created_at re-notifies
        assert await relay.poll_once() == 1
        assert "❤️ @cat.example" in tg.sent[2][1]
