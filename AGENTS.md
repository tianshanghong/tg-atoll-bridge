# Repository Guide (`AGENTS.md`)

Instructions for coding agents maintaining or deploying `tg-atoll-bridge`.

## Architecture Map

```
src/tg_atoll_bridge/
├── cli.py              # CLI commands: init, check, run, backfill-web, backfill-export, reconcile, status
├── wizard.py           # Interactive .env (mode 0600) + hardened docker-compose.yml generator
├── config.py           # Dotenv loader + validated frozen Config dataclass
├── models.py           # CanonicalMedia, CanonicalPost, PreparedMedia (stable telegram_file_unique_id)
├── ports.py            # Protocol interfaces: AtollGateway, TelegramGateway, StateRepository, MediaLoader
├── store.py            # SQLite WAL state repository + automatic ALTER TABLE migrations
├── formatting.py       # UTF-16 Telegram entities, Desktop JSON, and web HTML -> CommonMark + quote/hashtags
├── media.py            # should_download_media policy, EXIF-safe WebP resize, mandatory ffmpeg OGG->MP3
├── atoll.py            # Async Atoll REST client (/api/upload, /api/post_*, /api/notifications_list)
├── telegram.py         # Async Telegram Bot API client, parser, and album merger
├── sync.py             # Idempotent SyncEngine, DefaultMediaLoader, edit media preservation, reconcile
├── backfill_web.py     # Public https://t.me/s/<channel> scraper (sibling album IDs, own_domains)
├── backfill_export.py  # Telegram Desktop result.json loader (timestamp-based album grouping)
├── album_buffer.py     # Sliding debounce buffer for media_group_id with min pending update_id
├── notifications.py    # NotificationRelay: first-boot seed, chronological delivery, (id, created_at) dedupe
├── dm_router.py        # OwnerDmRouter: strict owner-only /status, /help, and DM reply -> Atoll
└── daemon.py           # Thin runtime orchestrator with crash-safe offset watermarks
```

## Development & TDD Commands

Always follow **RED → GREEN → REFACTOR** when changing behavior:

```bash
uv sync --dev
uv run ruff check src tests
uv run pytest -v
uv run tg-atoll-bridge --help
```

## Critical Invariants (Do Not Break)

1. **UTF-16 offsets**: Telegram Bot API entity offsets are UTF-16 code units — always slice via UTF-16-LE encoding in `formatting.py`, and peel leading/trailing whitespace outside emphasis delimiters.
2. **Voice/audio transcoding**: Go's `http.DetectContentType` sniffs `OggS` as `application/ogg`, which Atoll rejects. Always transcode voice and non-MP3 audio to MP3 via `ffmpeg`.
3. **Edit media preservation**: Telegram `edited_channel_post` sends only the primary message of an album. Pass `media=None` when editing a multi-message album via a single message, and reuse `media_ids` when `telegram_file_unique_id` / `media_fingerprint` is unchanged.
4. **Crash-safe offset watermarks**: Never advance `last_update_id` past transient 5xx/network errors or unflushed `AlbumDebouncer` items; advance past permanent 4xx errors to avoid poison-pill deadlocks.
5. **Strict owner DM check**: Silently ignore private messages from anyone whose `from.id != OWNER_TELEGRAM_USER_ID`.
6. **Zero inbound ports**: Long polling only; keep `docker-compose.example.yml` hardened (`cap_drop: [ALL]`, `read_only: true`, `no-new-privileges:true`, egress network only).
7. **Startup backfill barrier & cross-source idempotency**: `AUTO_BACKFILL_ON_START=web` runs serially before live polling starts, skips permanently once `initial_backfill_done` is set, responds to `SIGTERM` between items/delays, and uses multi-tier `ReconcileIndex` (exact → plain text → unique timestamp) with blank hash/fingerprint on reconciled rows so `--update-existing` can upgrade media.
8. **Privacy**: Never commit `.env`, `*.db`, `result.json`, personal domains, tokens, or real user IDs.
