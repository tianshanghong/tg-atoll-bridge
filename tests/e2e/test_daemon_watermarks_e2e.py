from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.e2e.harness import E2EHarness, wait_until

CHANNEL = {"id": -100555, "username": "mock_channel", "type": "channel"}


def _chan(update_id: int, msg_id: int, text: str, **extra: Any) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": msg_id,
        "date": 1700000000 + msg_id,
        "chat": dict(CHANNEL),
        "text": text,
    }
    msg.update(extra)
    return {"update_id": update_id, "channel_post": msg}


def test_run_offset_watermarks_4xx_5xx_and_album_failures(e2e: E2EHarness, tmp_path: Path) -> None:
    e2e.write_env(
        TELEGRAM_CHANNEL_ID="-100555",
        ALBUM_DEBOUNCE_SECONDS="0.2",
        NOTIFY_POLL_SECONDS="0",
        LOG_LEVEL="INFO",
    )
    bridge = e2e.start_run(name="watermarks.log")
    try:
        wait_until(lambda: len(e2e.telegram.get_updates_calls) >= 1, message="initial getUpdates")

        # Permanent 4xx: advance watermark (no poison-pill deadlock), no post created.
        e2e.atoll.fail_next_create(400, 1, "Bad payload")
        e2e.telegram.push_update(_chan(3000, 600, "Bad request post"))
        e2e.wait_state("last_update_id", "3000", timeout=5.0)
        assert len(e2e.atoll.posts) == 0
        attempts_after_4xx = len(e2e.atoll.create_attempts)
        assert attempts_after_4xx == 1
        assert e2e.atoll.create_attempts[0]["status"] == 400
        wait_until(
            lambda: any(off is not None and off >= 3001 for off in e2e.telegram.get_updates_calls),
            message="polling advances after 4xx",
        )

        # Transient 5xx: one sync attempt makes 3 HTTP retries (~1.5s), fails, holds watermark,
        # sleeps, then Telegram redelivers the same update and the next attempt succeeds.
        e2e.atoll.fail_next_create(503, 3, "Atoll down")
        e2e.telegram.push_update(_chan(3001, 601, "Retry after outage"))
        wait_until(
            lambda: len(e2e.atoll.create_attempts) >= 4,
            timeout=8.0,
            message="at least 4 create attempts (3 failed + redelivery)",
        )
        failed_attempts = e2e.atoll.create_attempts[attempts_after_4xx : attempts_after_4xx + 3]
        assert [a["status"] for a in failed_attempts] == [503, 503, 503]
        # The first update's watermark stays committed at 3000 until the retry succeeds.
        assert e2e.state_value("last_update_id") == "3000"
        wait_until(
            lambda: any("Retry after outage" in str(p["content"]) for p in e2e.atoll.posts),
            timeout=10.0,
            message="retried post created",
        )
        assert e2e.post_with_content("Retry after outage")["content"] == "Retry after outage"
        e2e.wait_state("last_update_id", "3001", timeout=5.0)
        # Same update 3001 was requested again (offset 3001) after the transient failure.
        assert e2e.telegram.get_updates_calls.count(3001) >= 2

        # Permanent 4xx on an album advances watermark (skips poison pill) after debounce.
        updates_before = len(e2e.atoll.updates)
        e2e.atoll.fail_next_create(400, 1, "Bad album")
        e2e.telegram.push_update(
            _chan(
                3002,
                602,
                "Bad album",
                media_group_id="bad-album",
                photo=[{"file_id": "x", "file_unique_id": "ux", "width": 10, "height": 10}],
            )
        )
        e2e.telegram.push_update(
            _chan(
                3003,
                603,
                "",
                media_group_id="bad-album",
                photo=[{"file_id": "y", "file_unique_id": "uy", "width": 10, "height": 10}],
            )
        )
        e2e.wait_state("last_update_id", "3003", timeout=6.0)
        assert len(e2e.atoll.posts) == 1  # only "Retry after outage"
        assert len(e2e.atoll.updates) == updates_before

        # Transient 5xx on an album keeps the watermark held, allows Telegram redelivery to
        # re-buffer the album, and succeeds on retry without duplicating the post.
        attempts_before_album_retry = len(e2e.atoll.create_attempts)
        e2e.atoll.fail_next_create(503, 3, "Atoll down for album")
        e2e.telegram.push_update(
            _chan(3004, 604, "Transient album", media_group_id="retry-album")
        )
        e2e.telegram.push_update(
            _chan(3005, 605, "", media_group_id="retry-album")
        )
        wait_until(
            lambda: len(e2e.atoll.create_attempts) >= attempts_before_album_retry + 3,
            timeout=8.0,
            message="album transient failures",
        )
        album_failures = e2e.atoll.create_attempts[
            attempts_before_album_retry : attempts_before_album_retry + 3
        ]
        assert [a["status"] for a in album_failures] == [503, 503, 503]
        assert e2e.state_value("last_update_id") == "3003"
        wait_until(
            lambda: any("Transient album" in str(p["content"]) for p in e2e.atoll.posts),
            timeout=10.0,
            message="transient album retried successfully",
        )
        assert sum(1 for p in e2e.atoll.posts if "Transient album" in str(p["content"])) == 1
        e2e.wait_state("last_update_id", "3005", timeout=5.0)

        rc = bridge.stop()
        assert rc == 0, bridge.log_text()
        assert "Bridge stopped cleanly" in bridge.log_text()
    finally:
        if bridge.proc.poll() is None:
            bridge.proc.kill()
            bridge.proc.wait(timeout=5)
