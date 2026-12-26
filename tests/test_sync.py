import io
import json
from pathlib import Path

import httpx
import respx
from PIL import Image

from tg_atoll_bridge.atoll import AtollClient
from tg_atoll_bridge.config import Config
from tg_atoll_bridge.models import CanonicalMedia, CanonicalPost
from tg_atoll_bridge.store import Store
from tg_atoll_bridge.sync import SyncEngine
from tg_atoll_bridge.telegram import TelegramClient


def _cfg(tmp_path: Path) -> Config:
    return Config(
        atoll_base_url="https://atoll.example.com",
        atoll_token="secret-token",
        telegram_bot_token="123:abc",
        telegram_channel_username="my_channel",
        telegram_channel_id=-100123456,
        owner_telegram_user_id=99999,
        public_mirror_base_url="https://notes.example.com",
        data_dir=tmp_path,
    )


def _jpeg_bytes() -> bytes:
    img = Image.new("RGB", (600, 400), color=(40, 80, 120))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


@respx.mock
async def test_sync_create_skip_update_and_reply(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    create_calls: list[dict] = []
    update_calls: list[dict] = []

    def _create_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        create_calls.append(body)
        return httpx.Response(200, json={"url": f"https://atoll.example.com/p/{len(create_calls)}"})

    def _update_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        update_calls.append(body)
        return httpx.Response(200, json={"url": body["url"]})

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create_handler)
    respx.post("https://atoll.example.com/api/post_update").mock(side_effect=_update_handler)

    with Store(cfg.db_path) as store:
        async with AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll:
            engine = SyncEngine(cfg, store, atoll)

            parent = CanonicalPost(
                msg_ids=[1],
                primary_msg_id=1,
                published_at="2026-01-01T10:00:00Z",
                markdown="Parent post",
                quote_url="https://external.example/article",
            )
            r1 = await engine.sync_post(parent)
            assert r1.status == "created"
            assert r1.atoll_url == "https://atoll.example.com/p/1"
            assert "assisted" not in create_calls[0]
            assert create_calls[0]["refs"] == [{"rel": "quote", "url": "https://external.example/article"}]

            # Idempotent repeat skips
            r1_dup = await engine.sync_post(parent)
            assert r1_dup.status == "skipped_exists"
            assert len(create_calls) == 1

            # Edit triggers post_update
            edited = CanonicalPost(
                msg_ids=[1],
                primary_msg_id=1,
                published_at="2026-01-01T10:00:00Z",
                markdown="Parent post edited",
                quote_url="https://external.example/article",
            )
            r1_upd = await engine.sync_post(edited, update_existing=True)
            assert r1_upd.status == "updated"
            assert update_calls[0]["url"] == "https://atoll.example.com/p/1"

            # Reply resolves synced parent URL
            child = CanonicalPost(
                msg_ids=[2],
                primary_msg_id=2,
                published_at="2026-01-01T11:00:00Z",
                markdown="Follow-up",
                reply_to_msg_id=1,
            )
            r2 = await engine.sync_post(child)
            assert r2.status == "created"
            assert create_calls[1]["refs"] == [{"rel": "reply", "url": "https://atoll.example.com/p/1"}]

            # Reply to unsynced parent falls back to public mirror URL
            orphan = CanonicalPost(
                msg_ids=[5],
                primary_msg_id=5,
                published_at="2026-01-01T12:00:00Z",
                markdown="Orphan reply",
                reply_to_msg_id=404,
            )
            r3 = await engine.sync_post(orphan)
            assert r3.status == "created"
            assert create_calls[2]["refs"] == [{"rel": "reply", "url": "https://notes.example.com/posts/404"}]


@respx.mock
async def test_sync_reconcile_and_dry_run(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    respx.post("https://atoll.example.com/api/post_list").mock(
        return_value=httpx.Response(
            200,
            json={
                "posts": [
                    {
                        "url": "https://atoll.example.com/p/existing",
                        "published_at": "2026-02-01T00:00:00Z",
                        "content": "Already imported",
                    }
                ],
                "next": "",
            },
        )
    )
    create_route = respx.post("https://atoll.example.com/api/post_create").mock(
        return_value=httpx.Response(200, json={"url": "https://atoll.example.com/p/new"})
    )

    with Store(cfg.db_path) as store:
        async with AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll:
            engine = SyncEngine(cfg, store, atoll)
            index = await engine.reconcile_from_atoll()

            post = CanonicalPost(
                msg_ids=[20],
                primary_msg_id=20,
                published_at="2026-02-01T00:00:00Z",
                markdown="Already imported",
            )
            res = await engine.sync_post(post, reconciled_index=index)
            assert res.status == "reconciled"
            assert res.atoll_url == "https://atoll.example.com/p/existing"
            assert store.lookup_atoll_url(20) == "https://atoll.example.com/p/existing"
            assert not create_route.called

            new_post = CanonicalPost(
                msg_ids=[21],
                primary_msg_id=21,
                published_at="2026-02-02T00:00:00Z",
                markdown="Brand new",
            )
            dry = await engine.sync_post(new_post, dry_run=True, reconciled_index=index)
            assert dry.status == "dry_run"
            assert store.lookup_atoll_url(21) is None
            assert not create_route.called


@respx.mock
async def test_sync_file_too_big_fallback(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    respx.post("https://api.telegram.org/bot123:abc/getFile").mock(
        side_effect=[
            httpx.Response(200, json={"ok": False, "error_code": 400, "description": "Bad Request: file is too big"}),
            httpx.Response(200, json={"ok": True, "result": {"file_path": "thumbs/t1.jpg"}}),
        ]
    )
    respx.get("https://api.telegram.org/file/bot123:abc/thumbs/t1.jpg").mock(
        return_value=httpx.Response(200, content=_jpeg_bytes())
    )
    respx.post("https://atoll.example.com/api/upload").mock(
        return_value=httpx.Response(200, json={"id": "media123"})
    )
    captured: list[dict] = []

    def _create_handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={"url": "https://atoll.example.com/p/v1"})

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create_handler)

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            post = CanonicalPost(
                msg_ids=[30],
                primary_msg_id=30,
                published_at="2026-03-01T00:00:00Z",
                markdown="Big clip",
                media=[
                    CanonicalMedia(
                        kind="video",
                        filename="big.mp4",
                        mime_type="video/mp4",
                        telegram_file_id="vid_big",
                        thumb_telegram_file_id="thumb_1",
                    )
                ],
            )
            res = await engine.sync_post(post)
            assert res.status == "created"
            assert captured[0]["media"] == ["media123"]
            assert "[View full video](https://notes.example.com/posts/30)" in captured[0]["content"]


@respx.mock
async def test_sync_skips_downloading_non_image_document(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    get_file_route = respx.post("https://api.telegram.org/bot123:abc/getFile").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"file_path": "docs/report.pdf"}})
    )
    captured: list[dict] = []

    def _create_handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={"url": "https://atoll.example.com/p/doc1"})

    respx.post("https://atoll.example.com/api/post_create").mock(side_effect=_create_handler)

    with Store(cfg.db_path) as store:
        async with (
            AtollClient(cfg.atoll_base_url, cfg.atoll_token) as atoll,
            TelegramClient("123:abc") as tg,
        ):
            engine = SyncEngine(cfg, store, atoll, telegram=tg)
            post = CanonicalPost(
                msg_ids=[31],
                primary_msg_id=31,
                published_at="2026-03-02T00:00:00Z",
                markdown="Quarterly report",
                media=[
                    CanonicalMedia(
                        kind="document",
                        filename="report.pdf",
                        mime_type="application/pdf",
                        file_size=120_000,
                        telegram_file_id="doc_pdf_1",
                    )
                ],
            )
            res = await engine.sync_post(post)
            assert res.status == "created"
            assert not get_file_route.called
            assert "[Attachment (report.pdf)](https://notes.example.com/posts/31)" in captured[0]["content"]


class _FakeAtoll:
    def __init__(self) -> None:
        self.uploads: list[tuple[bytes, str, str, str]] = []
        self.creates: list[dict] = []
        self.updates: list[dict] = []
        self.posts_by_page: list[dict] = []

    async def profile_get(self) -> dict:
        return {"domain": "atoll.example.com"}

    async def upload_media(self, data: bytes, filename: str, mime_type: str, alt: str = "") -> dict:
        self.uploads.append((data, filename, mime_type, alt))
        return {"id": f"m{len(self.uploads)}"}

    async def post_create(
        self,
        content: str,
        *,
        media: list[str] | None = None,
        refs: list[dict[str, str]] | None = None,
        published_at: str | None = None,
        audience: str | None = None,
    ) -> dict:
        self.creates.append(
            {
                "content": content,
                "media": media,
                "refs": refs,
                "published_at": published_at,
                "audience": audience,
            }
        )
        return {"url": f"https://atoll.example.com/p/fake-{len(self.creates)}"}

    async def post_update(
        self,
        url: str,
        *,
        content: str | None = None,
        media: list[str] | None = None,
        quotes: list[str] | None = None,
    ) -> dict:
        self.updates.append({"url": url, "content": content, "media": media, "quotes": quotes})
        return {"url": url}

    async def post_list(self, *, only: str = "", before: str = "", limit: int = 100) -> dict:
        return {"posts": self.posts_by_page, "next": ""}

    async def notifications_list(self, *, before: str = "", limit: int = 50) -> dict:
        return {"notifications": []}


class _FakeMediaLoader:
    def __init__(self, payload: bytes | None = None) -> None:
        self.payload = payload
        self.calls: list[str] = []

    async def load(self, item: CanonicalMedia) -> tuple[bytes | None, bytes | None]:
        self.calls.append(item.filename)
        return self.payload, None

    async def aclose(self) -> None:
        return None


async def test_album_edit_preserves_all_media_and_sibling_rows(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    fake_atoll = _FakeAtoll()
    loader = _FakeMediaLoader(_jpeg_bytes())

    with Store(cfg.db_path) as store:
        engine = SyncEngine(cfg, store, fake_atoll, media_loader=loader)  # type: ignore[arg-type]

        album = CanonicalPost(
            msg_ids=[100, 101],
            primary_msg_id=100,
            media_group_id="grp-1",
            published_at="2026-04-01T00:00:00Z",
            markdown="Original album caption",
            media=[
                CanonicalMedia(
                    kind="photo",
                    filename="p1.jpg",
                    mime_type="image/jpeg",
                    telegram_file_id="fid1",
                    telegram_file_unique_id="uniq1",
                ),
                CanonicalMedia(
                    kind="photo",
                    filename="p2.jpg",
                    mime_type="image/jpeg",
                    telegram_file_id="fid2",
                    telegram_file_unique_id="uniq2",
                ),
            ],
        )
        r1 = await engine.sync_post(album)
        assert r1.status == "created"
        assert len(fake_atoll.uploads) == 2

        # Telegram edited_channel_post delivers only the primary message (1 photo),
        # so SyncEngine must preserve the album's existing media_ids (m1, m2) without wiping photo 2.
        edited_single = CanonicalPost(
            msg_ids=[100],
            primary_msg_id=100,
            media_group_id="grp-1",
            published_at="2026-04-01T00:00:00Z",
            markdown="Updated album caption",
            media=[
                CanonicalMedia(
                    kind="photo",
                    filename="p1.jpg",
                    mime_type="image/jpeg",
                    telegram_file_id="fid1-rotated",
                    telegram_file_unique_id="uniq1",
                )
            ],
        )
        r2 = await engine.sync_post(edited_single, update_existing=True)
        assert r2.status == "updated"
        assert len(fake_atoll.uploads) == 2  # no re-upload
        assert fake_atoll.updates[0]["media"] is None  # preserves existing album attachments
        assert fake_atoll.updates[0]["content"] == "Updated album caption"

        rec100 = store.get_synced(100)
        rec101 = store.get_synced(101)
        assert rec100 is not None and rec101 is not None
        assert rec100.media_ids == ["m1", "m2"]
        assert rec101.media_ids == ["m1", "m2"]
        assert rec100.content_hash == rec101.content_hash


async def test_single_photo_caption_edit_reuses_media_without_reupload(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    fake_atoll = _FakeAtoll()
    loader = _FakeMediaLoader(_jpeg_bytes())

    with Store(cfg.db_path) as store:
        engine = SyncEngine(cfg, store, fake_atoll, media_loader=loader)  # type: ignore[arg-type]

        post = CanonicalPost(
            msg_ids=[200],
            primary_msg_id=200,
            published_at="2026-04-02T00:00:00Z",
            markdown="Before edit",
            media=[
                CanonicalMedia(
                    kind="photo",
                    filename="photo_200.jpg",
                    mime_type="image/jpeg",
                    telegram_file_id="fid-old",
                    telegram_file_unique_id="uniq-200",
                )
            ],
        )
        await engine.sync_post(post)
        assert len(fake_atoll.uploads) == 1

        edited = CanonicalPost(
            msg_ids=[200],
            primary_msg_id=200,
            published_at="2026-04-02T00:00:00Z",
            markdown="After edit",
            media=[
                CanonicalMedia(
                    kind="photo",
                    filename="photo_200.jpg",
                    mime_type="image/jpeg",
                    telegram_file_id="fid-new-rotated",
                    telegram_file_unique_id="uniq-200",
                )
            ],
        )
        r = await engine.sync_post(edited, update_existing=True)
        assert r.status == "updated"
        assert len(fake_atoll.uploads) == 1  # reused!
        assert fake_atoll.updates[0]["media"] == ["m1"]
        assert fake_atoll.updates[0]["content"] == "After edit"


async def test_reconcile_matches_pdf_document_with_fallback_note(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    fake_atoll = _FakeAtoll()
    fake_atoll.posts_by_page = [
        {
            "url": "https://atoll.example.com/p/pdf-existing",
            "published_at": "2026-04-03T00:00:00Z",
            "content": "[Attachment (paper.pdf)](https://notes.example.com/posts/50)",
        }
    ]
    loader = _FakeMediaLoader(None)

    with Store(cfg.db_path) as store:
        engine = SyncEngine(cfg, store, fake_atoll, media_loader=loader)  # type: ignore[arg-type]
        index = await engine.reconcile_from_atoll()

        pdf_post = CanonicalPost(
            msg_ids=[50],
            primary_msg_id=50,
            published_at="2026-04-03T00:00:00Z",
            markdown="",
            media=[CanonicalMedia(kind="document", filename="paper.pdf", mime_type="application/pdf")],
        )
        res = await engine.sync_post(pdf_post, reconciled_index=index)
        assert res.status == "reconciled"
        assert res.atoll_url == "https://atoll.example.com/p/pdf-existing"
        assert len(fake_atoll.creates) == 0


async def test_sync_album_dedupes_when_any_member_msg_id_exists(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    fake_atoll = _FakeAtoll()
    loader = _FakeMediaLoader(_jpeg_bytes())

    with Store(cfg.db_path) as store:
        # Simulate backfill-web having recorded only message 11
        store.record_synced_post(
            msg_ids=[11],
            media_group_id=None,
            atoll_url="https://atoll.example.com/p/alb",
            content_hash="h-web",
            media_ids=["m1"],
            media_fingerprint="fp1",
            source="backfill_web",
            published_at="2026-04-04T00:00:00Z",
        )
        engine = SyncEngine(cfg, store, fake_atoll, media_loader=loader)  # type: ignore[arg-type]

        export_album = CanonicalPost(
            msg_ids=[10, 11],
            primary_msg_id=10,
            published_at="2026-04-04T00:00:00Z",
            markdown="Album caption",
            media=[
                CanonicalMedia(kind="photo", filename="10.jpg", mime_type="image/jpeg"),
                CanonicalMedia(kind="photo", filename="11.jpg", mime_type="image/jpeg"),
            ],
        )
        res = await engine.sync_post(export_album)
        assert res.status == "skipped_exists"
        assert res.atoll_url == "https://atoll.example.com/p/alb"
        assert len(fake_atoll.creates) == 0
        # Missing sibling ID 10 is automatically backfilled into the same Atoll URL
        assert store.lookup_atoll_url(10) == "https://atoll.example.com/p/alb"
        assert store.lookup_atoll_url(11) == "https://atoll.example.com/p/alb"


async def test_reconcile_cross_source_plain_text_and_unique_timestamp(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    fake_atoll = _FakeAtoll()
    fake_atoll.posts_by_page = [
        # Code block without language (from web HTML)
        {
            "url": "https://atoll.example.com/p/code",
            "published_at": "2026-04-05T00:00:00Z",
            "content": "```\nprint(1)\n```",
        },
        # Unsupported media fallback link (from web)
        {
            "url": "https://atoll.example.com/p/media-fb",
            "published_at": "2026-04-05T00:01:00Z",
            "content": "[View original post](https://notes.example.com/posts/12)",
        },
        # Two distinct posts at the exact same second -> unique-second fallback MUST NOT match
        {
            "url": "https://atoll.example.com/p/dup-a",
            "published_at": "2026-04-05T00:02:00Z",
            "content": "First distinct post",
        },
        {
            "url": "https://atoll.example.com/p/dup-b",
            "published_at": "2026-04-05T00:02:00Z",
            "content": "Second distinct post",
        },
    ]
    loader = _FakeMediaLoader(None)

    with Store(cfg.db_path) as store:
        engine = SyncEngine(cfg, store, fake_atoll, media_loader=loader)  # type: ignore[arg-type]
        index = await engine.reconcile_from_atoll()
        assert len(index) == 4

        # Export code block includes language tag `python` -> plain-text match succeeds
        code_post = CanonicalPost(
            msg_ids=[10],
            primary_msg_id=10,
            published_at="2026-04-05T00:00:00Z",
            markdown="```python\nprint(1)\n```",
        )
        r_code = await engine.sync_post(code_post, reconciled_index=index)
        assert r_code.status == "reconciled"
        assert r_code.atoll_url == "https://atoll.example.com/p/code"

        # Export media-only post has empty text, web had fallback link -> unique-second match succeeds
        media_post = CanonicalPost(
            msg_ids=[12],
            primary_msg_id=12,
            published_at="2026-04-05T00:01:00Z",
            markdown="",
            media=[CanonicalMedia(kind="photo", filename="12.jpg", mime_type="image/jpeg")],
        )
        r_media = await engine.sync_post(media_post, reconciled_index=index)
        assert r_media.status == "reconciled"
        assert r_media.atoll_url == "https://atoll.example.com/p/media-fb"

        # Unrelated 3rd post sharing timestamp with 2 distinct posts -> MUST NOT falsely match
        third = CanonicalPost(
            msg_ids=[13],
            primary_msg_id=13,
            published_at="2026-04-05T00:02:00Z",
            markdown="Third unrelated post",
        )
        r_third = await engine.sync_post(third, reconciled_index=index)
        assert r_third.status == "created"
        assert len(fake_atoll.creates) == 1


async def test_sync_partial_quote_internal_quote_cards_and_self_forward(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    fake_atoll = _FakeAtoll()
    loader = _FakeMediaLoader(None)

    with Store(cfg.db_path) as store:
        store.record_synced_post(
            msg_ids=[10],
            media_group_id=None,
            atoll_url="https://atoll.example.com/p/10",
            content_hash="h10",
            media_ids=[],
            source="live",
            published_at="2026-04-01T00:00:00Z",
        )
        store.record_synced_post(
            msg_ids=[11],
            media_group_id=None,
            atoll_url="https://atoll.example.com/p/11",
            content_hash="h11",
            media_ids=[],
            source="live",
            published_at="2026-04-02T00:00:00Z",
        )
        engine = SyncEngine(cfg, store, fake_atoll, media_loader=loader)  # type: ignore[arg-type]

        post = CanonicalPost(
            msg_ids=[20],
            primary_msg_id=20,
            published_at="2026-04-03T00:00:00Z",
            markdown="Compare [old](https://t.me/my_channel/10) with https://external.example/doc",
            reply_to_msg_id=11,
            reply_quote_markdown="Excerpt from https://t.me/my_channel/10\nsecond line",
            quote_url="https://external.example/doc",
            internal_quote_links=[
                ("https://t.me/my_channel/10", 10),
                ("https://t.me/my_channel/11", 11),  # same as reply_url -> must not duplicate as quote
                ("https://t.me/my_channel/20", 20),  # self -> skip
            ],
            forwarded_from="My Channel",
            forwarded_from_url="https://t.me/my_channel/10",
            forwarded_from_msg_id=10,
        )
        res = await engine.sync_post(post)
        assert res.status == "created"
        created = fake_atoll.creates[0]
        assert created["content"].startswith("*Forwarded from [My Channel](https://atoll.example.com/p/10)*")
        assert "> Excerpt from https://atoll.example.com/p/10\n> second line" in created["content"]
        assert "[old](https://atoll.example.com/p/10)" in created["content"]
        # Internal quote comes FIRST (primary card), followed by external quote_url.
        assert created["refs"] == [
            {"rel": "reply", "url": "https://atoll.example.com/p/11"},
            {"rel": "quote", "url": "https://atoll.example.com/p/10"},
            {"rel": "quote", "url": "https://external.example/doc"},
        ]

        # Updating with an extra internal quote link must change content_hash and send updated quotes.
        store.record_synced_post(
            msg_ids=[12],
            media_group_id=None,
            atoll_url="https://atoll.example.com/p/12",
            content_hash="h12",
            media_ids=[],
            source="live",
            published_at="2026-04-02T01:00:00Z",
        )
        edited = CanonicalPost(
            msg_ids=[20],
            primary_msg_id=20,
            published_at="2026-04-03T00:00:00Z",
            markdown="Compare [old](https://t.me/my_channel/10) and https://notes.example.com/posts/12",
            reply_to_msg_id=11,
            reply_quote_markdown="Excerpt from https://t.me/my_channel/10\nsecond line",
            quote_url="https://external.example/doc",
            internal_quote_links=[
                ("https://t.me/my_channel/10", 10),
                ("https://notes.example.com/posts/12", 12),
            ],
            forwarded_from="My Channel",
            forwarded_from_url="https://t.me/my_channel/10",
            forwarded_from_msg_id=10,
        )
        upd = await engine.sync_post(edited, update_existing=True)
        assert upd.status == "updated"
        assert fake_atoll.updates[0]["quotes"] == [
            "https://atoll.example.com/p/10",
            "https://atoll.example.com/p/12",
            "https://external.example/doc",
        ]
        assert "https://atoll.example.com/p/12" in fake_atoll.updates[0]["content"]


async def test_reply_from_owner_dm_includes_partial_quote_and_quote_refs(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    fake_atoll = _FakeAtoll()
    loader = _FakeMediaLoader(None)

    with Store(cfg.db_path) as store:
        engine = SyncEngine(cfg, store, fake_atoll, media_loader=loader)  # type: ignore[arg-type]
        await engine.reply_from_owner_dm(
            target_atoll_url="https://alice.example/p/42",
            markdown="See https://atoll.example.com/p/10",
            media_items=[],
            fallback_url="https://alice.example/p/42",
            reply_quote_markdown="Alice's snippet",
            quote_urls=[
                "https://atoll.example.com/p/10",
                "https://alice.example/p/42",  # target reply URL -> skip
                "https://atoll.example.com/p/10",  # duplicate -> skip
            ],
        )
        assert fake_atoll.creates[0]["content"] == "> Alice's snippet\n\nSee https://atoll.example.com/p/10"
        assert fake_atoll.creates[0]["refs"] == [
            {"rel": "reply", "url": "https://alice.example/p/42"},
            {"rel": "quote", "url": "https://atoll.example.com/p/10"},
        ]


async def test_edit_prevents_self_quote_loop_but_allows_other_own_atoll_post(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    fake_atoll = _FakeAtoll()
    loader = _FakeMediaLoader(None)

    with Store(cfg.db_path) as store:
        store.record_synced_post(
            msg_ids=[30],
            media_group_id=None,
            atoll_url="https://atoll.example.com/posts/self123",
            content_hash="old-hash",
            media_ids=[],
            source="live",
            published_at="2026-04-06T00:00:00Z",
        )
        engine = SyncEngine(cfg, store, fake_atoll, media_loader=loader)  # type: ignore[arg-type]

        self_edit = CanonicalPost(
            msg_ids=[30],
            primary_msg_id=30,
            published_at="2026-04-06T00:00:00Z",
            markdown="Self ref https://atoll.example.com/posts/self123",
            quote_url="https://atoll.example.com/posts/self123",
        )
        r1 = await engine.sync_post(self_edit, update_existing=True)
        assert r1.status == "updated"
        assert fake_atoll.updates[0]["quotes"] == []

        other_edit = CanonicalPost(
            msg_ids=[30],
            primary_msg_id=30,
            published_at="2026-04-06T00:00:00Z",
            markdown="Other ref https://atoll.example.com/posts/other456",
            quote_url="https://atoll.example.com/posts/other456",
        )
        r2 = await engine.sync_post(other_edit, update_existing=True)
        assert r2.status == "updated"
        assert fake_atoll.updates[1]["quotes"] == ["https://atoll.example.com/posts/other456"]



