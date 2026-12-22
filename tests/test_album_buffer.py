import asyncio

from tg_atoll_bridge.album_buffer import AlbumDebouncer
from tg_atoll_bridge.models import CanonicalMedia, CanonicalPost


def _post(msg_id: int, group_id: str, caption: str = "") -> CanonicalPost:
    return CanonicalPost(
        msg_ids=[msg_id],
        primary_msg_id=msg_id,
        media_group_id=group_id,
        published_at="2026-05-01T00:00:00Z",
        markdown=caption,
        media=[CanonicalMedia(kind="photo", filename=f"p{msg_id}.jpg", mime_type="image/jpeg")],
    )


async def test_album_debouncer_merges_resets_timer_and_tracks_min_update_id() -> None:
    flushed: list[tuple[CanonicalPost, list[int]]] = []

    async def on_flush(merged: CanonicalPost, update_ids: list[int]) -> None:
        flushed.append((merged, update_ids))

    buf = AlbumDebouncer(debounce_seconds=0.08, on_flush=on_flush)
    buf.add(_post(10, "g1", "Album caption"), update_id=50)
    assert buf.min_pending_update_id() == 50

    await asyncio.sleep(0.05)
    assert len(flushed) == 0  # timer not fired yet

    buf.add(_post(11, "g1"), update_id=51)
    assert buf.min_pending_update_id() == 50

    await asyncio.sleep(0.05)
    assert len(flushed) == 0  # timer reset when second item arrived

    await asyncio.sleep(0.06)
    assert len(flushed) == 1
    merged, update_ids = flushed[0]
    assert merged.msg_ids == [10, 11]
    assert merged.markdown == "Album caption"
    assert len(merged.media) == 2
    assert update_ids == [50, 51]
    assert buf.min_pending_update_id() is None


async def test_album_debouncer_flush_all_on_shutdown() -> None:
    flushed: list[tuple[CanonicalPost, list[int]]] = []

    async def on_flush(merged: CanonicalPost, update_ids: list[int]) -> None:
        flushed.append((merged, update_ids))

    buf = AlbumDebouncer(debounce_seconds=10.0, on_flush=on_flush)
    buf.add(_post(20, "g2", "Shutdown album"), update_id=70)
    buf.add(_post(21, "g2"), update_id=71)
    await buf.flush_all()

    assert len(flushed) == 1
    assert flushed[0][0].msg_ids == [20, 21]
    assert flushed[0][1] == [70, 71]
    assert buf.min_pending_update_id() is None
