# tg-atoll-bridge

A lightweight, single-writer bridge from a **Telegram public channel** to an **Atoll** instance, with idempotent history backfill, smart media transcoding, and optional **Atoll notification → owner DM** delivery with direct reply support.

```mermaid
flowchart LR
    TG["Telegram Channel"] -->|"Bot API long polling"| B["tg-atoll-bridge"]
    WEB["t.me/s/channel or result.json"] -->|"Idempotent backfill"| B
    B -->|"SQLite mapping"| DB[("bridge.db")]
    B -->|"POST /api/upload & /api/post_*"| A["Atoll Instance"]
    A -->|"POST /api/notifications_list"| B
    B -->|"DM to owner only"| DM["Owner Telegram DM"]
    DM -->|"Reply to notification"| B
```

## Features

- **Single-writer architecture** — Keep posting in Telegram; broadcasts flow one-way to Atoll without creating noisy bidirectional loops.
- **Zero inbound ports** — Uses Bot API long polling, so it runs safely inside a private Docker egress network with no reverse proxy or open port.
- **Idempotent backfill (2 sources)** — Migrate existing channel history cleanly with either:
  - `backfill-web` (scrapes public `https://t.me/s/<channel>` pages, no Telegram Desktop required), or
  - `backfill-export` (reads Telegram Desktop `result.json` with full original media).
- **Crash-safe deduplication** — Stores every `tg_msg_id -> atoll_url` mapping (including all messages in an album) in SQLite, and optionally reconciles against Atoll `post_list` before backfilling.
- **Album aggregation & reply threading** — Groups `media_group_id` messages with a configurable debounce window and maps Telegram self-replies to Atoll `rel: "reply"` references (falling back to your public mirror or `t.me` link when older parents are missing).
- **Exact UTF-16 entity conversion** — Converts Telegram `entities` / `caption_entities` to Markdown using UTF-16 code-unit offsets so CJK text and emojis never shift formatting.
- **Link cards & opt-out tags** — Adds the first external URL as an Atoll `quote` reference for link preview cards; skips posts containing configurable hashtags (default `#nosync,#tgonly`).
- **Owner DM notifications & replies** — Polls Atoll notifications (replies, quotes, mentions, reactions, follows, group invites), seeds existing events on first boot (no spam), DMs only `OWNER_TELEGRAM_USER_ID`, and lets you reply directly to any replyable notification DM to post an Atoll reply.

## Media & Format Handling

Atoll validates uploads via content sniffing (`image/jpeg`, `image/png`, `image/gif`, `image/webp`, `video/mp4`, `video/webm`, `audio/mpeg`, `audio/wave`, `audio/ogg`).

| Telegram media | Handling |
| --- | --- |
| **Photo / image doc** | EXIF-transposed, resized to `<= MAX_IMAGE_DIM` (default `1600px`), encoded as WebP (`q=82`). Animated GIFs are kept as GIF when within size limit. |
| **Voice (`.oga`) & non-MP3 audio** | Always transcoded via `ffmpeg` to MP3 (`audio/mpeg`, 96 kbps). Go's `http.DetectContentType` sniffs Ogg headers as `application/ogg`, which Atoll rejects — transcoding to MP3 avoids this cleanly. |
| **Video / Animation / Video Note** | Uploaded directly if MP4/WebM and `<= MAX_VIDEO_MB` (default `5 MB`). Larger or unavailable files upload the thumbnail (as WebP, if available) plus a fallback link to the original post. |
| **Stickers** | Animated `.tgs` (Lottie) stickers are always skipped. Static `.webp`/`.webm` stickers are skipped unless `SYNC_STICKERS=true`. |
| **Non-media documents** (PDF, ZIP, etc.) | Not uploaded to Atoll; converted to a text note with the filename and fallback link. |

## Quickstart

### 1. Create a Bot & Atoll Token

1. Message `@BotFather` in Telegram (Web, mobile, or Desktop) to create a bot and copy `TELEGRAM_BOT_TOKEN`.
2. Add the bot as an **administrator** of your public channel (read-only is sufficient; disable posting/editing rights if desired).
3. In your Atoll instance settings, create a dedicated API token (`ATOLL_TOKEN`).
4. *(Optional, for DM notifications & replies)* Find your numeric Telegram user ID (`OWNER_TELEGRAM_USER_ID`) and send `/start` once to your bot so it is allowed to DM you.

### 2. Configure Environment

```bash
cp .env.example .env
# Edit .env with your ATOLL_BASE_URL, ATOLL_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL_USERNAME
```

### 3. Verify Connectivity

```bash
uv sync
uv run tg-atoll-bridge check
```

### 4. Backfill History (Idempotent)

Preview without writing anything:

```bash
uv run tg-atoll-bridge backfill-web --dry-run --limit 10
```

Run a small sample first, then the full history:

```bash
uv run tg-atoll-bridge backfill-web --limit 5
uv run tg-atoll-bridge backfill-web
```

If you later export Telegram Desktop `result.json` (which includes full-resolution media and files truncated on `t.me/s/`), upgrade existing records in place:

```bash
uv run tg-atoll-bridge backfill-export ./export/result.json --update-existing
```

### 5. Run Live with Docker

```bash
cp docker-compose.example.yml docker-compose.yml
# Point image to your built image or ghcr.io/<owner>/tg-atoll-bridge@sha256:<digest>
docker compose up -d
```

## CLI Reference

All commands automatically load `.env` from the current directory (without overriding existing environment variables); pass `--env-file <path>` to use another file.

| Command | Description |
| --- | --- |
| `tg-atoll-bridge check` | Verify config, Atoll API, Telegram Bot API, `ffmpeg`, and SQLite access. |
| `tg-atoll-bridge run` | Start live channel sync and optional Atoll notification polling daemon. |
| `tg-atoll-bridge backfill-web [options]` | Backfill from public `https://t.me/s/<channel>`. Options: `--dry-run`, `--estimate-media`, `--limit N`, `--min-id N`, `--max-id N`, `--delay SEC`, `--no-reconcile`, `--update-existing`. |
| `tg-atoll-bridge backfill-export <result.json> [options]` | Backfill from a Telegram Desktop `result.json` export with the same options. |
| `tg-atoll-bridge reconcile` | Fetch `post_list` from Atoll and report reconciliation coverage. |
| `tg-atoll-bridge status` | Show local SQLite sync counts and polling cursors. |

## Architecture

- `ports.py` — `Protocol` interfaces (`AtollGateway`, `TelegramGateway`, `StateRepository`, `MediaLoader`) for clean dependency inversion and fast in-memory testing.
- `sync.py` — Idempotent sync engine with `DefaultMediaLoader`, edit media preservation (multi-message albums and caption-only edits using stable `file_unique_id`), and deterministic fallback reconciliation.
- `album_buffer.py` — Sliding debounce buffer for Telegram `media_group_id` albums with pending update-ID watermark tracking.
- `notifications.py` — Atoll notification polling, first-boot seeding, reaction re-notification, and reply target registration.
- `dm_router.py` — Strict owner-only Telegram DM command and reply handler.
- `daemon.py` — Thin runtime orchestrator with crash-safe offset watermarks (holds offset on transient 5xx failures and unflushed albums; advances past permanent 4xx errors).
- `media.py` — Per-kind download policy (`should_download_media`), EXIF-safe WebP compression, and mandatory `ffmpeg` OGG→MP3 voice transcoding.

## Security Notes

- **Dedicated revocable token** — Create a separate Atoll API token for the bridge. Note that Atoll currently treats bearer tokens identically to owner sessions.
- **Strict owner DM check** — Private messages and replies from any Telegram user other than `OWNER_TELEGRAM_USER_ID` are silently ignored.
- **Container hardening** — The image runs as non-root UID `10001`; `docker-compose.example.yml` enables `cap_drop: [ALL]`, `read_only: true`, `no-new-privileges`, and an egress-only network with no published ports.
- **Do not commit `.env` or `bridge.db`** — Both are excluded in `.gitignore`.

## Development

```bash
uv sync --dev
uv run ruff check src tests
uv run pytest -v
```

## License

MIT — see [LICENSE](LICENSE).
