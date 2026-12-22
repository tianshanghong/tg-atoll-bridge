from __future__ import annotations

import json
import stat
from pathlib import Path

from tests.e2e.harness import E2EHarness
from tg_atoll_bridge.config import load_dotenv_file


def test_init_wizard_validation_secret_hiding_and_docker_compose(
    e2e: E2EHarness, tmp_path: Path
) -> None:
    wdir = tmp_path / "wizard"
    wdir.mkdir()
    env_path = wdir / ".env"
    answers = "\n".join(
        [
            "not-a-url",
            "https://atoll.example.com/",
            "atoll-tok#secret",  # Atoll token (getpass reads stdin when not a TTY)
            "",
            "@my_channel",
            "123456:tg-bot-token",  # bot token
            "not-numeric",
            "123456789",
            "https://notes.example.com/",
            "./my data",
        ]
    ) + "\n"
    result = e2e.run_raw_cli(
        "init", "--output", str(env_path), input_text=answers, cwd=wdir
    )
    assert result.returncode == 0, result.stderr
    assert env_path.is_file()
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    parsed = load_dotenv_file(env_path)
    assert parsed["ATOLL_BASE_URL"] == "https://atoll.example.com"
    assert parsed["ATOLL_TOKEN"] == "atoll-tok#secret"
    assert parsed["TELEGRAM_BOT_TOKEN"] == "123456:tg-bot-token"
    assert parsed["TELEGRAM_CHANNEL_USERNAME"] == "my_channel"
    assert parsed["OWNER_TELEGRAM_USER_ID"] == "123456789"
    assert parsed["PUBLIC_MIRROR_BASE_URL"] == "https://notes.example.com"
    assert parsed["DATA_DIR"] == "./my data"

    combined = result.stdout + result.stderr
    assert "Please enter a valid http:// or https:// URL." in combined
    assert "This field is required." in combined
    assert "Please enter a numeric Telegram user ID" in combined
    assert "atoll-tok#secret" not in combined
    assert "123456:tg-bot-token" not in combined
    assert "tg-atoll-bridge check" in result.stdout
    assert "backfill-web --dry-run --limit 10" in result.stdout
    assert "tg-atoll-bridge run" in result.stdout

    # Refuse to overwrite unless confirmed.
    declined = e2e.run_raw_cli(
        "init", "--output", str(env_path), input_text="n\n", cwd=wdir
    )
    assert declined.returncode == 1
    assert load_dotenv_file(env_path)["ATOLL_BASE_URL"] == "https://atoll.example.com"

    # Docker mode writes hardened compose without published ports.
    ddir = tmp_path / "wizard-docker"
    ddir.mkdir()
    docker_env = ddir / ".env"
    docker_answers = "\n".join(
        [
            "https://atoll.example.com",
            "atoll-secret",
            "my_channel",
            "",  # no bot token
            "",  # no owner id
            "",  # no mirror
        ]
    ) + "\n"
    docker_result = e2e.run_raw_cli(
        "init",
        "--docker",
        "--force",
        "--output",
        str(docker_env),
        input_text=docker_answers,
        cwd=ddir,
    )
    assert docker_result.returncode == 0, docker_result.stderr
    parsed_docker = load_dotenv_file(docker_env)
    assert parsed_docker["DATA_DIR"] == "/data"
    assert parsed_docker["TELEGRAM_BOT_TOKEN"] == ""
    compose = (ddir / "docker-compose.yml").read_text(encoding="utf-8")
    assert "ghcr.io/tianshanghong/tg-atoll-bridge:latest" in compose
    assert "cap_drop:" in compose and "ALL" in compose
    assert "read_only: true" in compose
    assert "tmpfs:" in compose and "/tmp" in compose
    assert "no-new-privileges:true" in compose
    assert "networks:" in compose and "egress" in compose
    assert "ports:" not in compose
    assert "docker compose up -d" in docker_result.stdout


def test_check_ok_optional_telegram_and_config_errors(
    e2e: E2EHarness, tmp_path: Path
) -> None:
    result = e2e.run_cli("check")
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "ffmpeg: ok" in out
    assert "sqlite: ok" in out
    assert "atoll: ok (domain=mock.atoll.test, name=Mock Atoll)" in out
    assert "telegram: ok (@mock_bot, id=999000)" in out
    assert e2e.atoll.profile_gets == 1
    assert "getMe" in e2e.telegram.methods

    # Without a bot token check still succeeds and skips Telegram.
    e2e.write_env(TELEGRAM_BOT_TOKEN=None)
    result2 = e2e.run_cli("check")
    assert result2.returncode == 0, result2.stdout + result2.stderr
    assert "telegram: skipped (TELEGRAM_BOT_TOKEN not set)" in result2.stdout
    assert e2e.telegram.methods.count("getMe") == 1

    # Missing required Atoll URL fails loudly.
    e2e.write_env(ATOLL_BASE_URL=None)
    bad = e2e.run_cli("check")
    assert bad.returncode != 0
    assert "ATOLL_BASE_URL is required" in bad.stderr

    # Invalid integer config fails validation.
    e2e.write_env(OWNER_TELEGRAM_USER_ID="not-an-int")
    bad2 = e2e.run_cli("check")
    assert bad2.returncode != 0
    assert "OWNER_TELEGRAM_USER_ID must be an integer" in bad2.stderr


def test_status_and_reconcile_pagination(e2e: E2EHarness, tmp_path: Path) -> None:
    empty = e2e.run_cli("status")
    assert empty.returncode == 0, empty.stderr
    data = json.loads(empty.stdout)
    assert data == {
        "synced_message_ids": 0,
        "synced_atoll_posts": 0,
        "notified_events": 0,
        "dm_reply_targets": 0,
        "last_update_id": None,
        "notifications_seeded": None,
        "initial_backfill_done": None,
    }

    for idx in range(5):
        e2e.atoll.add_existing_post(
            f"https://mock.atoll.test/p/{idx + 1}",
            f"2026-01-0{idx + 1}T00:00:00Z",
            f"Existing post {idx + 1}",
        )
    e2e.atoll.post_list_page_size = 2
    e2e.atoll.reset_requests()
    result = e2e.run_cli("reconcile")
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["atoll_indexed"] == 5
    assert payload["local"]["synced_atoll_posts"] == 0
    post_list_calls = [r for r in e2e.atoll.requests if r["path"] == "/api/post_list"]
    assert len(post_list_calls) == 3

    # Default .env in the working directory is loaded automatically.
    workdir = tmp_path / "cwd-env"
    workdir.mkdir()
    (workdir / ".env").write_text(e2e.env_file.read_text(encoding="utf-8"), encoding="utf-8")
    default_env = e2e.run_raw_cli("status", cwd=workdir)
    assert default_env.returncode == 0, default_env.stderr
    assert json.loads(default_env.stdout)["synced_atoll_posts"] == 0
    assert "test-token" not in default_env.stdout
