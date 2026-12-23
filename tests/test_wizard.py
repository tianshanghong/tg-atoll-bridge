import io
import stat
from pathlib import Path

import pytest

from tg_atoll_bridge.cli import build_parser
from tg_atoll_bridge.config import load_dotenv_file
from tg_atoll_bridge.wizard import _default_secret_input, run_init_wizard


def _feed(answers: list[str]):
    it = iter(answers)
    return lambda _prompt: next(it)


def test_wizard_validates_normalizes_and_writes_0600_env(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    lines: list[str] = []

    rc = run_init_wizard(
        output_path=env_path,
        docker_mode=False,
        force=False,
        input_fn=_feed(
            [
                "not-a-url",  # invalid -> re-prompt
                "https://atoll.example.com/",  # valid, trailing slash stripped
                "@my_channel",  # leading @ stripped
                "not-numeric",  # invalid -> re-prompt
                "123456789",  # owner user id
                "https://notes.example.com/",  # public mirror
                "./my data",  # space tests safe quoting
            ]
        ),
        secret_fn=_feed(
            [
                "atoll-tok#secret",  # contains # tests safe quoting
                "123456:tg-bot-token",
            ]
        ),
        output_fn=lines.append,
    )
    assert rc == 0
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

    output_text = "\n".join(lines)
    assert "tg-atoll-bridge check" in output_text
    assert "backfill-web --dry-run --limit 10" in output_text
    assert "tg-atoll-bridge run" in output_text
    assert "atoll-tok#secret" not in output_text
    assert "123456:tg-bot-token" not in output_text


def test_wizard_refuses_overwrite_unless_confirmed_or_forced(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("KEEP_ME=1\n", encoding="utf-8")

    rc_decline = run_init_wizard(
        output_path=env_path,
        docker_mode=False,
        force=False,
        input_fn=_feed(["n"]),
        secret_fn=_feed([]),
        output_fn=lambda _msg: None,
    )
    assert rc_decline == 1
    assert env_path.read_text(encoding="utf-8") == "KEEP_ME=1\n"

    rc_force = run_init_wizard(
        output_path=env_path,
        docker_mode=False,
        force=True,
        input_fn=_feed(
            [
                "https://atoll.example.com",
                "my_channel",
                "",  # skip owner id
                "",  # skip mirror
                "./data",
            ]
        ),
        secret_fn=_feed(["tok", ""]),
        output_fn=lambda _msg: None,
    )
    assert rc_force == 0
    assert "KEEP_ME" not in env_path.read_text(encoding="utf-8")


def test_wizard_docker_mode_sets_data_dir_and_writes_hardened_compose(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    compose_path = tmp_path / "docker-compose.yml"
    lines: list[str] = []

    rc = run_init_wizard(
        output_path=env_path,
        compose_path=compose_path,
        docker_mode=True,
        force=True,
        input_fn=_feed(
            [
                "https://atoll.example.com",
                "my_channel",
                "987654",
                "",
            ]
        ),
        secret_fn=_feed(["atoll-secret", "bot-secret"]),
        output_fn=lines.append,
    )
    assert rc == 0
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600
    parsed = load_dotenv_file(env_path)
    assert parsed["DATA_DIR"] == "/data"

    compose = compose_path.read_text(encoding="utf-8")
    assert "ghcr.io/tianshanghong/tg-atoll-bridge:latest" in compose
    assert "cap_drop:" in compose and "ALL" in compose
    assert "read_only: true" in compose
    assert "tmpfs:" in compose and "/tmp" in compose
    assert "no-new-privileges:true" in compose
    assert "egress" in compose
    assert "ports:" not in compose

    output_text = "\n".join(lines)
    assert "docker compose run --rm tg-atoll-bridge check" in output_text
    assert "docker compose run --rm tg-atoll-bridge backfill-web --dry-run --limit 10" in output_text
    assert "docker compose run --rm tg-atoll-bridge backfill-web" in output_text
    assert "docker compose up -d" in output_text


def test_cli_parser_init_subcommand() -> None:
    parser = build_parser()
    args = parser.parse_args(["init", "--docker", "--force", "--output", "/tmp/x.env"])
    assert args.command == "init"
    assert args.docker is True
    assert args.force is True
    assert args.output == "/tmp/x.env"


def test_default_secret_input_reads_non_tty_stdin_without_echoing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_stdin = io.StringIO("super-secret-value\n")
    monkeypatch.setattr("sys.stdin", fake_stdin)

    val = _default_secret_input("Token: ")
    assert val == "super-secret-value"
    captured = capsys.readouterr()
    assert "super-secret-value" not in captured.out
    assert "super-secret-value" not in captured.err
    assert "Token: " in captured.err

    with pytest.raises(EOFError):
        _default_secret_input("Token: ")
