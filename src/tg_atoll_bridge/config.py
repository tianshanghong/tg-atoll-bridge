from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


def load_dotenv_file(path: Path) -> dict[str, str]:
    """Load simple KEY=VALUE entries from a dotenv file without overriding existing env vars."""
    if not path.is_file():
        return {}
    loaded: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        loaded[key] = val
    return loaded


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_opt_int(raw: str | None, name: str) -> int | None:
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _parse_int(raw: str | None, default: int, name: str) -> int:
    val = _parse_opt_int(raw, name)
    return default if val is None else val


def _parse_float(raw: str | None, default: float, name: str) -> float:
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


def _parse_auto_backfill(raw: str | None) -> str:
    if raw is None:
        return "false"
    val = raw.strip().lower()
    if val in {"", "false", "0", "off", "no"}:
        return "false"
    if val in {"web", "true", "1", "yes", "on"}:
        return "web"
    raise ValueError(
        f"AUTO_BACKFILL_ON_START must be 'false' or 'web', got {raw!r}"
    )


def _parse_hashtags(raw: str | None) -> tuple[str, ...]:
    source = "#nosync,#tgonly" if raw is None else raw
    tags: list[str] = []
    for part in source.split(","):
        tag = part.strip().lower()
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = "#" + tag
        if tag not in tags:
            tags.append(tag)
    return tuple(tags)


@dataclass(frozen=True)
class Config:
    atoll_base_url: str
    atoll_token: str
    telegram_bot_token: str | None
    telegram_channel_username: str
    telegram_channel_id: int | None
    owner_telegram_user_id: int | None
    public_mirror_base_url: str | None
    data_dir: Path
    album_debounce_seconds: float = 2.5
    notify_poll_seconds: int = 60
    max_image_dim: int = 1600
    image_webp_quality: int = 82
    max_video_mb: float = 5.0
    max_audio_mb: float = 5.0
    skip_hashtags: tuple[str, ...] = ("#nosync", "#tgonly")
    sync_stickers: bool = False
    log_level: str = "INFO"
    auto_backfill_on_start: str = "false"
    auto_backfill_delay: float = 0.8
    auto_backfill_min_id: int | None = None
    auto_backfill_limit: int | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "bridge.db"

    @property
    def max_video_bytes(self) -> int:
        return int(self.max_video_mb * 1024 * 1024)

    @property
    def max_audio_bytes(self) -> int:
        return int(self.max_audio_mb * 1024 * 1024)

    @property
    def own_domains(self) -> set[str]:
        domains: set[str] = set()
        for url in (self.atoll_base_url, self.public_mirror_base_url):
            if not url:
                continue
            host = urlparse(url).hostname
            if host:
                domains.add(host.lower())
        return domains

    def fallback_post_url(self, msg_id: int) -> str:
        if self.public_mirror_base_url:
            return f"{self.public_mirror_base_url}/posts/{msg_id}"
        return f"https://t.me/{self.telegram_channel_username}/{msg_id}"

    @classmethod
    def from_env(
        cls,
        *,
        require_bot: bool = True,
        require_atoll: bool = True,
        env: Mapping[str, str] | None = None,
        env_file: Path | None = None,
    ) -> Config:
        if env is None:
            src: dict[str, str] = {}
            if env_file is not None:
                src.update(load_dotenv_file(env_file))
            src.update(os.environ)
        else:
            src = dict(env)

        atoll_base_url = src.get("ATOLL_BASE_URL", "").strip().rstrip("/")
        atoll_token = src.get("ATOLL_TOKEN", "").strip()
        bot_token = src.get("TELEGRAM_BOT_TOKEN", "").strip() or None
        channel_username = src.get("TELEGRAM_CHANNEL_USERNAME", "").strip().lstrip("@")
        channel_id = _parse_opt_int(src.get("TELEGRAM_CHANNEL_ID"), "TELEGRAM_CHANNEL_ID")
        owner_id = _parse_opt_int(src.get("OWNER_TELEGRAM_USER_ID"), "OWNER_TELEGRAM_USER_ID")
        mirror = src.get("PUBLIC_MIRROR_BASE_URL", "").strip().rstrip("/") or None
        data_dir = Path(src.get("DATA_DIR", "/data").strip() or "/data")

        if require_atoll:
            if not atoll_base_url:
                raise ValueError("ATOLL_BASE_URL is required")
            if not atoll_token:
                raise ValueError("ATOLL_TOKEN is required")
        if require_bot and not bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN is required")
        if not channel_username:
            raise ValueError("TELEGRAM_CHANNEL_USERNAME is required")

        return cls(
            atoll_base_url=atoll_base_url,
            atoll_token=atoll_token,
            telegram_bot_token=bot_token,
            telegram_channel_username=channel_username,
            telegram_channel_id=channel_id,
            owner_telegram_user_id=owner_id,
            public_mirror_base_url=mirror,
            data_dir=data_dir,
            album_debounce_seconds=_parse_float(
                src.get("ALBUM_DEBOUNCE_SECONDS"), 2.5, "ALBUM_DEBOUNCE_SECONDS"
            ),
            notify_poll_seconds=_parse_int(
                src.get("NOTIFY_POLL_SECONDS"), 60, "NOTIFY_POLL_SECONDS"
            ),
            max_image_dim=_parse_int(src.get("MAX_IMAGE_DIM"), 1600, "MAX_IMAGE_DIM"),
            image_webp_quality=_parse_int(
                src.get("IMAGE_WEBP_QUALITY"), 82, "IMAGE_WEBP_QUALITY"
            ),
            max_video_mb=_parse_float(src.get("MAX_VIDEO_MB"), 5.0, "MAX_VIDEO_MB"),
            max_audio_mb=_parse_float(src.get("MAX_AUDIO_MB"), 5.0, "MAX_AUDIO_MB"),
            skip_hashtags=_parse_hashtags(src.get("SKIP_HASHTAGS")),
            sync_stickers=_parse_bool(src.get("SYNC_STICKERS"), False),
            log_level=src.get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
            auto_backfill_on_start=_parse_auto_backfill(src.get("AUTO_BACKFILL_ON_START")),
            auto_backfill_delay=_parse_float(
                src.get("AUTO_BACKFILL_DELAY"), 0.8, "AUTO_BACKFILL_DELAY"
            ),
            auto_backfill_min_id=_parse_opt_int(
                src.get("AUTO_BACKFILL_MIN_ID"), "AUTO_BACKFILL_MIN_ID"
            ),
            auto_backfill_limit=_parse_opt_int(
                src.get("AUTO_BACKFILL_LIMIT"), "AUTO_BACKFILL_LIMIT"
            ),
        )
