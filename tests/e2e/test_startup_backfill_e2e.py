from __future__ import annotations

import json
from pathlib import Path

from tests.e2e import fixtures as fx
from tests.e2e.harness import E2EHarness, wait_until

CHANNEL = {"id": -100555, "username": "mock_channel", "type": "channel"}


def _msg_block(msg_id: int, inner: str, ts: str) -> str:
    return f"""
<div class="tgme_widget_message" data-post="mock_channel/{msg_id}">
  {inner}
  <div class="tgme_widget_message_footer">
    <time datetime="{ts}"></time>
  </div>
</div>
"""


def test_startup_backfill_live_handoff_and_restart_skip(e2e: E2EHarness) -> None:
    e2e.web.add_file("p12.jpg", fx.jpeg_bytes((120, 80), (10, 180, 90)), "image/jpeg")
    page = (
        "<html><body>"
        + _msg_block(
            10,
            '<div class="tgme_widget_message_text js-message_text">History parent #10</div>',
            "2026-01-01T00:00:00+00:00",
        )
        + _msg_block(
            11,
            '<a class="tgme_widget_message_reply" href="https://t.me/mock_channel/10"></a>'
            '<div class="tgme_widget_message_text js-message_text">History reply #11</div>',
            "2026-01-01T00:01:00+00:00",
        )
        + _msg_block(
            12,
            '<a class="tgme_widget_message_photo_wrap" href="https://t.me/mock_channel/12"'
            " style=\"background-image:url('https://t.me/file/p12.jpg')\"></a>"
            '<div class="tgme_widget_message_text js-message_text">History photo #12</div>',
            "2026-01-01T00:02:00+00:00",
        )
        + "</body></html>"
    )
    e2e.web.set_page(page)
    e2e.write_env(
        TELEGRAM_CHANNEL_ID="-100555",
        AUTO_BACKFILL_ON_START="web",
        AUTO_BACKFILL_DELAY="0",
        NOTIFY_POLL_SECONDS="0",
        MAX_IMAGE_DIM="64",
    )

    bridge = e2e.start_run(name="startup_backfill.log")
    try:
        e2e.wait_state("initial_backfill_done", "web", timeout=8.0)
        assert len(e2e.atoll.posts) == 3
        p10 = e2e.post_with_content("History parent #10")
        p11 = e2e.post_with_content("History reply #11")
        assert {"rel": "reply", "url": p10["url"]} in p11["refs"]

        # Overlapping boundary live update for #12 is deduplicated; #13 replies directly to #10.
        wait_until(lambda: len(e2e.telegram.get_updates_calls) >= 1, message="live polling starts")
        e2e.telegram.push_update(
            {
                "update_id": 100,
                "channel_post": {
                    "message_id": 12,
                    "date": 1767225720,
                    "chat": dict(CHANNEL),
                    "caption": "History photo #12",
                    "photo": [{"file_id": "unused", "file_unique_id": "u12", "width": 100, "height": 80}],
                },
            }
        )
        e2e.telegram.push_update(
            {
                "update_id": 101,
                "channel_post": {
                    "message_id": 13,
                    "date": 1767226000,
                    "chat": dict(CHANNEL),
                    "text": "Live reply to #10",
                    "reply_to_message": {"message_id": 10},
                },
            }
        )
        e2e.wait_state("last_update_id", "101", timeout=6.0)
        assert len(e2e.atoll.posts) == 4
        p13 = e2e.post_with_content("Live reply to #10")
        assert {"rel": "reply", "url": p10["url"]} in p13["refs"]
        assert bridge.stop() == 0
    finally:
        if bridge.proc.poll() is None:
            bridge.proc.kill()
            bridge.proc.wait(timeout=5)

    # Restart skips t.me/s/ completely and handles #14 live immediately.
    web_hits_before = len(e2e.web.requests)
    bridge2 = e2e.start_run(name="startup_backfill_restart.log")
    try:
        wait_until(
            lambda: any(off is not None and off >= 102 for off in e2e.telegram.get_updates_calls),
            message="restarted polling resumes at 102",
        )
        assert len(e2e.web.requests) == web_hits_before
        e2e.telegram.push_update(
            {
                "update_id": 102,
                "channel_post": {
                    "message_id": 14,
                    "date": 1767227000,
                    "chat": dict(CHANNEL),
                    "text": "Post after restart",
                },
            }
        )
        e2e.wait_state("last_update_id", "102", timeout=6.0)
        assert e2e.post_with_content("Post after restart")["content"] == "Post after restart"
        assert bridge2.stop() == 0
    finally:
        if bridge2.proc.poll() is None:
            bridge2.proc.kill()
            bridge2.proc.wait(timeout=5)


def test_startup_backfill_sigterm_interrupt_and_resume(e2e: E2EHarness) -> None:
    blocks = [
        _msg_block(
            i,
            f'<div class="tgme_widget_message_text js-message_text">Interrupt post #{i}</div>',
            f"2026-01-02T00:0{i}:00+00:00",
        )
        for i in range(1, 5)
    ]
    e2e.web.set_page("<html><body>" + "".join(blocks) + "</body></html>")
    e2e.write_env(
        AUTO_BACKFILL_ON_START="web",
        AUTO_BACKFILL_DELAY="0.6",
        NOTIFY_POLL_SECONDS="0",
    )

    bridge1 = e2e.start_run(name="interrupt1.log")
    try:
        wait_until(lambda: len(e2e.atoll.posts) >= 1, timeout=6.0, message="first post synced")
        rc1 = bridge1.stop()
        assert rc1 == 0, bridge1.log_text()
        assert e2e.state_value("initial_backfill_done") is None
        assert 1 <= len(e2e.atoll.posts) < 4
    finally:
        if bridge1.proc.poll() is None:
            bridge1.proc.kill()
            bridge1.proc.wait(timeout=5)

    e2e.write_env(
        AUTO_BACKFILL_ON_START="web",
        AUTO_BACKFILL_DELAY="0",
        NOTIFY_POLL_SECONDS="0",
    )
    bridge2 = e2e.start_run(name="interrupt2.log")
    try:
        e2e.wait_state("initial_backfill_done", "web", timeout=8.0)
        assert len(e2e.atoll.posts) == 4
        assert bridge2.stop() == 0
    finally:
        if bridge2.proc.poll() is None:
            bridge2.proc.kill()
            bridge2.proc.wait(timeout=5)


def test_cross_source_web_then_export_idempotency(e2e: E2EHarness, tmp_path: Path) -> None:
    page = (
        "<html><body>"
        + _msg_block(
            50,
            '<div class="tgme_widget_message_text js-message_text"><pre><code>print(1)</code></pre></div>',
            "2026-04-05T00:00:00+00:00",
        )
        + _msg_block(
            51,
            '<div class="message_media_not_supported_wrap">'
            '<div class="message_media_not_supported">Too big</div></div>',
            "2026-04-05T00:01:00+00:00",
        )
        + "</body></html>"
    )
    e2e.web.set_page(page)
    e2e.write_env(MAX_IMAGE_DIM="64")

    r_web = e2e.run_cli("backfill-web", "--delay", "0")
    assert r_web.returncode == 0, r_web.stdout + r_web.stderr
    assert len(e2e.atoll.posts) == 2

    export_dir = tmp_path / "export"
    export_dir.mkdir()
    photo_path = export_dir / "photo_51.jpg"
    photo_path.write_bytes(fx.jpeg_bytes((120, 80), (200, 120, 40)))
    export_json = export_dir / "result.json"
    export_json.write_text(
        json.dumps(
            {
                "name": "Mock",
                "messages": [
                    {
                        "id": 50,
                        "type": "message",
                        "date": "2026-04-05T00:00:00+00:00",
                        "text_entities": [{"type": "pre", "text": "print(1)", "language": "python"}],
                    },
                    {
                        "id": 51,
                        "type": "message",
                        "date": "2026-04-05T00:01:00+00:00",
                        "photo": "photo_51.jpg",
                        "text": "",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    # 1) Same bridge.db -> skipped_exists, 0 duplicates.
    r_same = e2e.run_cli("backfill-export", str(export_json), "--delay", "0")
    assert r_same.returncode == 0, r_same.stdout + r_same.stderr
    assert len(e2e.atoll.posts) == 2
    assert "'skipped_exists': 2" in r_same.stdout
    assert e2e.status_json()["synced_atoll_posts"] == 2

    # 2) Simulate lost bridge.db -> cross-source reconcile matches both with 0 duplicates.
    db_file = e2e.data_dir / "bridge.db"
    db_file.unlink()
    r_reconcile = e2e.run_cli("backfill-export", str(export_json), "--delay", "0")
    assert r_reconcile.returncode == 0, r_reconcile.stdout + r_reconcile.stderr
    assert "reconciled" in r_reconcile.stdout
    assert len(e2e.atoll.posts) == 2

    # 3) --update-existing upgrades #51 with local high-res media in place (still 2 posts).
    r_upgrade = e2e.run_cli(
        "backfill-export", str(export_json), "--update-existing", "--delay", "0"
    )
    assert r_upgrade.returncode == 0, r_upgrade.stdout + r_upgrade.stderr
    assert len(e2e.atoll.posts) == 2
    assert len(e2e.atoll.uploads) == 1
