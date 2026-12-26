from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections import Counter
from pathlib import Path

from tg_atoll_bridge.atoll import AtollClient
from tg_atoll_bridge.backfill_export import load_export_history
from tg_atoll_bridge.backfill_web import fetch_channel_history
from tg_atoll_bridge.config import Config
from tg_atoll_bridge.daemon import BridgeDaemon
from tg_atoll_bridge.media import ffmpeg_available
from tg_atoll_bridge.models import CanonicalPost
from tg_atoll_bridge.store import Store
from tg_atoll_bridge.sync import SyncEngine
from tg_atoll_bridge.telegram import TelegramClient, redact_bot_token
from tg_atoll_bridge.wizard import run_init_wizard


class _BotTokenRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        redacted = redact_bot_token(rendered)
        if redacted != rendered:
            record.msg = redacted
            record.args = ()
        return True


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx/httpcore log full request URLs at INFO level, which exposes Telegram bot tokens.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    root = logging.getLogger()
    for handler in root.handlers:
        if not any(isinstance(f, _BotTokenRedactingFilter) for f in handler.filters):
            handler.addFilter(_BotTokenRedactingFilter())


async def _cmd_check(env_file: Path) -> int:
    config = Config.from_env(require_bot=False, require_atoll=True, env_file=env_file)
    _setup_logging(config.log_level)

    print(f"ffmpeg: {'ok' if ffmpeg_available() else 'MISSING (voice/audio transcoding unavailable)'}")
    with Store(config.db_path) as store:
        print(f"sqlite: ok ({config.db_path})")
        print(f"state: {json.dumps(store.stats())}")

    async with AtollClient(config.atoll_base_url, config.atoll_token) as atoll:
        profile = await atoll.profile_get()
        print(f"atoll: ok (domain={profile.get('domain')}, name={profile.get('name')})")

    if config.telegram_bot_token:
        async with TelegramClient(config.telegram_bot_token) as tg:
            me = await tg.get_me()
            print(f"telegram: ok (@{me.get('username')}, id={me.get('id')})")
    else:
        print("telegram: skipped (TELEGRAM_BOT_TOKEN not set)")

    return 0


async def _cmd_run(env_file: Path) -> int:
    config = Config.from_env(require_bot=True, require_atoll=True, env_file=env_file)
    _setup_logging(config.log_level)
    assert config.telegram_bot_token is not None

    with Store(config.db_path) as store:
        async with (
            AtollClient(config.atoll_base_url, config.atoll_token) as atoll,
            TelegramClient(config.telegram_bot_token) as tg,
        ):
            engine = SyncEngine(config, store, atoll, telegram=tg)
            daemon = BridgeDaemon(config, store, atoll, tg, engine)
            await daemon.run()
    return 0


async def _run_backfill(posts: list[CanonicalPost], args: argparse.Namespace, config: Config) -> int:
    if args.limit is not None:
        posts = posts[: args.limit]

    print(f"Prepared {len(posts)} post(s) for backfill (dry_run={args.dry_run})")
    counts: Counter[str] = Counter()
    total_media_bytes = 0

    with Store(config.db_path) as store:
        async with AtollClient(config.atoll_base_url, config.atoll_token) as atoll:
            engine = SyncEngine(config, store, atoll)
            try:
                reconciled_index = None
                if not args.no_reconcile:
                    reconciled_index = await engine.reconcile_from_atoll()

                for idx, post in enumerate(posts, start=1):
                    res = await engine.sync_post(
                        post,
                        dry_run=args.dry_run,
                        update_existing=args.update_existing,
                        reconciled_index=reconciled_index,
                        estimate_media=args.dry_run and args.estimate_media,
                    )
                    counts[res.status] += 1
                    total_media_bytes += res.media_bytes
                    if res.status in {"created", "updated", "dry_run", "reconciled"}:
                        print(
                            f"[{idx}/{len(posts)}] msg={post.msg_ids} {res.status} "
                            f"media={res.media_count} ({res.media_bytes}B) {res.atoll_url or res.detail}"
                        )
                    if args.delay > 0 and res.status in {"created", "updated"}:
                        await asyncio.sleep(args.delay)
            finally:
                await engine.aclose()

    print(
        f"Done: {dict(counts)} total_media_mb={total_media_bytes / (1024 * 1024):.2f}"
    )
    return 0


async def _cmd_backfill_web(args: argparse.Namespace) -> int:
    config = Config.from_env(require_bot=False, require_atoll=True, env_file=Path(args.env_file))
    _setup_logging(config.log_level)
    posts = await fetch_channel_history(
        config.telegram_channel_username,
        min_id=args.min_id,
        max_id=args.max_id,
        page_delay=0.2,
        own_domains=config.own_domains,
        mirror_base_url=config.public_mirror_base_url,
        atoll_base_url=config.atoll_base_url,
    )
    return await _run_backfill(posts, args, config)


async def _cmd_backfill_export(args: argparse.Namespace) -> int:
    config = Config.from_env(require_bot=False, require_atoll=True, env_file=Path(args.env_file))
    _setup_logging(config.log_level)
    export_path = Path(args.export_json)
    if not export_path.is_file():
        print(f"Export file not found: {export_path}", file=sys.stderr)
        return 1
    posts = load_export_history(
        export_path,
        min_id=args.min_id,
        max_id=args.max_id,
        own_domains=config.own_domains,
        channel_username=config.telegram_channel_username,
        mirror_base_url=config.public_mirror_base_url,
        atoll_base_url=config.atoll_base_url,
    )
    return await _run_backfill(posts, args, config)


async def _cmd_reconcile(env_file: Path) -> int:
    config = Config.from_env(require_bot=False, require_atoll=True, env_file=env_file)
    _setup_logging(config.log_level)
    with Store(config.db_path) as store:
        async with AtollClient(config.atoll_base_url, config.atoll_token) as atoll:
            engine = SyncEngine(config, store, atoll)
            try:
                index = await engine.reconcile_from_atoll()
                print(json.dumps({"atoll_indexed": len(index), "local": store.stats()}, indent=2))
            finally:
                await engine.aclose()
    return 0


def _cmd_status(env_file: Path) -> int:
    config = Config.from_env(require_bot=False, require_atoll=False, env_file=env_file)
    with Store(config.db_path) as store:
        print(json.dumps(store.stats(), indent=2))
    return 0


def _add_backfill_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--dry-run", action="store_true", help="Preview actions without modifying Atoll or SQLite")
    p.add_argument("--estimate-media", action="store_true", help="Download and transcode media during --dry-run to estimate size")
    p.add_argument("--limit", type=int, default=None, help="Process at most N posts")
    p.add_argument("--min-id", type=int, default=None, help="Minimum Telegram message ID (inclusive)")
    p.add_argument("--max-id", type=int, default=None, help="Maximum Telegram message ID (inclusive)")
    p.add_argument("--delay", type=float, default=0.8, help="Delay in seconds between writes (default: 0.8)")
    p.add_argument("--no-reconcile", action="store_true", help="Skip fetching Atoll post_list before backfill")
    p.add_argument("--update-existing", action="store_true", help="Update already-synced posts when content changes")


def _add_env_file_arg(p: argparse.ArgumentParser, *, is_root: bool = False) -> None:
    kwargs: dict[str, object] = {
        "help": "Path to .env file (default: .env)",
    }
    if is_root:
        kwargs["default"] = ".env"
    else:
        kwargs["default"] = argparse.SUPPRESS
    p.add_argument("--env-file", **kwargs)  # type: ignore[arg-type]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tg-atoll-bridge",
        description="One-way Telegram channel to Atoll bridge with idempotent backfill.",
    )
    _add_env_file_arg(parser, is_root=True)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("check", "Verify configuration, Atoll API, Telegram Bot API, ffmpeg, and SQLite"),
        ("run", "Run live Telegram channel bridge and Atoll notification poller"),
        ("reconcile", "Fetch Atoll post_list and compare with local state"),
        ("status", "Show local SQLite sync counts and cursors"),
    ):
        sp = sub.add_parser(name, help=help_text)
        _add_env_file_arg(sp)

    bw = sub.add_parser("backfill-web", help="Idempotently backfill from public https://t.me/s/<channel>")
    _add_env_file_arg(bw)
    _add_backfill_args(bw)

    be = sub.add_parser("backfill-export", help="Idempotently backfill from Telegram Desktop result.json")
    be.add_argument("export_json", help="Path to Telegram Desktop result.json")
    _add_env_file_arg(be)
    _add_backfill_args(be)

    init_p = sub.add_parser("init", help="Interactive wizard to create .env (and optional docker-compose.yml)")
    init_p.add_argument("--output", default=".env", help="Destination .env path (default: .env)")
    init_p.add_argument("--docker", action="store_true", help="Also generate a hardened docker-compose.yml and set DATA_DIR=/data")
    init_p.add_argument("--force", action="store_true", help="Overwrite an existing .env file without prompting")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command
    if cmd == "init":
        return run_init_wizard(
            output_path=Path(args.output),
            docker_mode=bool(args.docker),
            force=bool(args.force),
        )
    env_file = Path(args.env_file)
    if cmd == "status":
        return _cmd_status(env_file)
    if cmd == "check":
        return asyncio.run(_cmd_check(env_file))
    if cmd == "run":
        return asyncio.run(_cmd_run(env_file))
    if cmd == "reconcile":
        return asyncio.run(_cmd_reconcile(env_file))
    if cmd == "backfill-web":
        return asyncio.run(_cmd_backfill_web(args))
    if cmd == "backfill-export":
        return asyncio.run(_cmd_backfill_export(args))
    parser.error(f"Unknown command: {cmd}")
    return 2
