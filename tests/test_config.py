from pathlib import Path

import pytest

from tg_atoll_bridge.cli import build_parser
from tg_atoll_bridge.config import Config, load_dotenv_file


def test_load_dotenv_file_parses_entries_without_overriding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        """
# Comment line

ATOLL_BASE_URL=https://atoll.example.com/
export ATOLL_TOKEN="quoted-secret"
TELEGRAM_CHANNEL_USERNAME='@my_channel'
EXISTING_KEY=from_file
EMPTY_KEY=
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("EXISTING_KEY", "already_set")
    monkeypatch.delenv("ATOLL_BASE_URL", raising=False)
    monkeypatch.delenv("ATOLL_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHANNEL_USERNAME", raising=False)
    monkeypatch.delenv("EMPTY_KEY", raising=False)

    loaded = load_dotenv_file(env_path)
    assert loaded == {
        "ATOLL_BASE_URL": "https://atoll.example.com/",
        "ATOLL_TOKEN": "quoted-secret",
        "TELEGRAM_CHANNEL_USERNAME": "@my_channel",
        "EMPTY_KEY": "",
    }

    assert load_dotenv_file(tmp_path / "missing.env") == {}


def test_config_from_env_loads_env_file_and_normalizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "ATOLL_BASE_URL=https://atoll.example.com/\n"
        "ATOLL_TOKEN=tok-123\n"
        "TELEGRAM_CHANNEL_USERNAME=@my_channel\n"
        "PUBLIC_MIRROR_BASE_URL=https://notes.example.com/\n",
        encoding="utf-8",
    )
    for k in (
        "ATOLL_BASE_URL",
        "ATOLL_TOKEN",
        "TELEGRAM_CHANNEL_USERNAME",
        "PUBLIC_MIRROR_BASE_URL",
        "TELEGRAM_BOT_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)

    cfg = Config.from_env(require_bot=False, env_file=env_path)
    assert cfg.atoll_base_url == "https://atoll.example.com"
    assert cfg.telegram_channel_username == "my_channel"
    assert cfg.own_domains == {"atoll.example.com", "notes.example.com"}
    assert cfg.fallback_post_url(42) == "https://notes.example.com/posts/42"

    cfg_no_mirror = Config.from_env(
        require_bot=False,
        env={
            "ATOLL_BASE_URL": "https://atoll.example.com",
            "ATOLL_TOKEN": "tok",
            "TELEGRAM_CHANNEL_USERNAME": "my_channel",
        },
    )
    assert cfg_no_mirror.fallback_post_url(42) == "https://t.me/my_channel/42"


def test_config_from_env_validation_errors() -> None:
    with pytest.raises(ValueError, match="ATOLL_BASE_URL"):
        Config.from_env(require_bot=False, env={"ATOLL_TOKEN": "t", "TELEGRAM_CHANNEL_USERNAME": "c"})
    with pytest.raises(ValueError, match="TELEGRAM_CHANNEL_ID"):
        Config.from_env(
            require_bot=False,
            env={
                "ATOLL_BASE_URL": "https://a.example",
                "ATOLL_TOKEN": "t",
                "TELEGRAM_CHANNEL_USERNAME": "c",
                "TELEGRAM_CHANNEL_ID": "not-an-int",
            },
        )
    with pytest.raises(ValueError, match="MAX_VIDEO_MB"):
        Config.from_env(
            require_bot=False,
            env={
                "ATOLL_BASE_URL": "https://a.example",
                "ATOLL_TOKEN": "t",
                "TELEGRAM_CHANNEL_USERNAME": "c",
                "MAX_VIDEO_MB": "abc",
            },
        )


def test_cli_parser_accepts_env_file_flag_before_and_on_subcommand() -> None:
    parser = build_parser()
    args_default = parser.parse_args(["status"])
    assert str(args_default.env_file) == ".env"

    args_before = parser.parse_args(["--env-file", "/tmp/custom.env", "check"])
    assert str(args_before.env_file) == "/tmp/custom.env"

    args_after = parser.parse_args(["backfill-web", "--env-file", "/tmp/sub.env", "--dry-run"])
    assert str(args_after.env_file) == "/tmp/sub.env"
    assert args_after.dry_run is True


def test_auto_backfill_config_parsing_and_validation() -> None:
    base = {
        "ATOLL_BASE_URL": "https://atoll.example.com",
        "ATOLL_TOKEN": "tok",
        "TELEGRAM_CHANNEL_USERNAME": "my_channel",
    }
    default_cfg = Config.from_env(require_bot=False, env=base)
    assert default_cfg.auto_backfill_on_start == "false"
    assert default_cfg.auto_backfill_delay == 0.8
    assert default_cfg.auto_backfill_min_id is None
    assert default_cfg.auto_backfill_limit is None

    for truthy in ("web", "WEB", "true", "1", "yes"):
        cfg = Config.from_env(
            require_bot=False,
            env={
                **base,
                "AUTO_BACKFILL_ON_START": truthy,
                "AUTO_BACKFILL_DELAY": "0.25",
                "AUTO_BACKFILL_MIN_ID": "10",
                "AUTO_BACKFILL_LIMIT": "25",
            },
        )
        assert cfg.auto_backfill_on_start == "web"
        assert cfg.auto_backfill_delay == 0.25
        assert cfg.auto_backfill_min_id == 10
        assert cfg.auto_backfill_limit == 25

    for falsy in ("", "false", "0", "off", "no"):
        cfg = Config.from_env(
            require_bot=False, env={**base, "AUTO_BACKFILL_ON_START": falsy}
        )
        assert cfg.auto_backfill_on_start == "false"

    with pytest.raises(ValueError, match="AUTO_BACKFILL_ON_START"):
        Config.from_env(require_bot=False, env={**base, "AUTO_BACKFILL_ON_START": "ftp"})


def test_package_version_matches_pyproject() -> None:
    import tomllib

    import tg_atoll_bridge

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert tg_atoll_bridge.__version__ == expected

