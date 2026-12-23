<h1 align="center">tg-atoll-bridge</h1>

<p align="center">Write in Telegram. Own your social graph on Atoll.</p>

<p align="center">
  <strong>English</strong> · <a href="./README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/tianshanghong/tg-atoll-bridge/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/tianshanghong/tg-atoll-bridge/ci.yml?branch=main&amp;style=flat-square&amp;label=CI&amp;labelColor=18181b&amp;color=0d9488" alt="CI status"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-MIT-0d9488?style=flat-square&amp;labelColor=18181b" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-52525b?style=flat-square&amp;labelColor=18181b" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/docker-amd64%20%7C%20arm64-52525b?style=flat-square&amp;labelColor=18181b" alt="Docker multi-arch">
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/hero-light.svg">
    <img src="./assets/hero-light.svg" alt="tg-atoll-bridge architecture: Telegram Channel sends posts through Bridge to Atoll, while Atoll mentions send TG alerts to Telegram Bot DM and DM replies post back to Atoll" width="100%">
  </picture>
</p>

`tg-atoll-bridge` is a lightweight, single-writer bridge that mirrors your public Telegram channel to your [**Atoll**](https://atoll.land) instance — with idempotent history backfill, automatic WebP/MP3 media conversion, zero open ports, and private **Atoll → Telegram Bot DM** replies.

> **Why not two-way sync?** A Telegram channel is a `1 → N` broadcast stream; Atoll is an `M ↔ N` decentralized social network. Two-way sync dumps out-of-context replies into your channel. This bridge keeps your channel clean and routes all social interactions privately through your Bot DM.

---

## Get Started in 60 Seconds

### For Humans — One-Line Setup

**With Docker (no Python or `ffmpeg` needed on host):**

```bash
docker run --rm -it -u "$(id -u):$(id -g)" -v "$PWD:/work" -w /work ghcr.io/tianshanghong/tg-atoll-bridge:latest init --docker
```

**With `uv` (installs `tg-atoll-bridge` on `$PATH`; requires `ffmpeg` for voice/audio transcoding):**

```bash
uv tool install git+https://github.com/tianshanghong/tg-atoll-bridge && tg-atoll-bridge init
```

The interactive wizard hides secret input, saves `.env` with `chmod 600` (plus a hardened `docker-compose.yml` with `--docker`), and prints your exact next commands (`check`, `backfill-web --dry-run --limit 10`, backfill, and `docker compose up -d` / `run`).

> Before starting, grab two values: a bot token from `@BotFather` (add the bot as a read-only admin of your channel) and a dedicated API token from your Atoll settings.

### For AI Agents — Paste One Prompt

Paste this directly into **Claude Code**, **Codex**, **Antigravity**, or **Cursor** (full EN & 中文 prompts in [`AGENT_PROMPT.md`](./AGENT_PROMPT.md)):

```text
Set up tg-atoll-bridge (https://github.com/tianshanghong/tg-atoll-bridge) to bridge my public Telegram channel one-way to my Atoll instance with optional owner DM notifications and replies. Ask me only for missing inputs (Atoll URL, channel username, uv vs Docker Compose, DM preference, backfill scope). Never print, echo, or commit tokens, .env, or bridge.db. Create a chmod 600 .env via `tg-atoll-bridge init` (use `-u "$(id -u):$(id -g)"` with Docker), verify with `check`, preview with `backfill-web --dry-run --limit 10` before any full import, and use the hardened docker-compose.example.yml if deploying with Docker.
```

---

## The Signature Workflow: Private DM Reply Loop

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/dm-loop-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/dm-loop-light.svg">
    <img src="./assets/dm-loop-light.svg" alt="Telegram Bot DM reply loop posting cleanly back to an Atoll thread" width="100%">
  </picture>
</p>

- **Zero channel pollution** — Replies, quotes, mentions, reactions, follows, and group invites go strictly to `OWNER_TELEGRAM_USER_ID`'s private DM.
- **Reply without leaving Telegram** — Swipe/reply to any replyable notification DM (text, photo, partial quote, or internal post link) to post directly back to that Atoll thread via `rel: "reply"`.
- **Silent on first boot** — Seeds existing Atoll notifications on startup so you never get flooded.
- **Hard allowlist** — Private messages from any Telegram user other than the owner are silently dropped.

---

## Key Features

- **Idempotent backfill (2 sources)** — Migrate existing posts with `backfill-web` (scrapes public `https://t.me/s/<channel>`, no Telegram Desktop needed) or `backfill-export` (loads Telegram Desktop `result.json` with full original media). Re-run safely anytime.
- **Rich quotes & internal cross-links** — Turns Telegram partial text quotes (`quote` / `reply_to_quote`) into leading Markdown `> ` blockquotes. Rewrites links to your earlier channel or mirror posts into Atoll URLs and promotes them as primary `rel: "quote"` cards ahead of external links.
- **Crash-safe & edit-safe** — SQLite `WAL` tracks every `tg_msg_id → atoll_url` mapping (including multi-photo album siblings). Holds Telegram polling offsets on transient 5xx outages and unflushed albums; preserves album photos and skips redundant re-uploads on caption-only edits using stable `file_unique_id`.
- **Pixel-accurate formatting** — Converts Telegram `entities` / `caption_entities` using UTF-16 code-unit offsets so CJK text and multi-byte emojis never shift bold, italic, links, blockquotes, or backtick-safe code fences. Strips stray whitespace outside CommonMark delimiters and prevents `#hashtag`, `@mention`, `mailto:`, and `tel:` links from creating spurious quote cards.
- **Structured messages & opt-out tags** — Supports `external_reply`, linked forward attributions (with self-channel forward quotes), polls with options, and venues/locations with OpenStreetMap links. Skips syncing any post tagged `#nosync` or `#tgonly` (configurable).
- **Zero inbound ports** — Pure outbound Bot API long polling; drops straight into an isolated egress-only Docker network.

## Media & Format Handling

Atoll validates uploads via content sniffing (`jpeg`, `png`, `gif`, `webp`, `mp4`, `webm`, `mp3`, `wav`, `audio/ogg`).

| Telegram media | What `tg-atoll-bridge` does |
| --- | --- |
| **Photo / image document** | EXIF-transposed, resized to `<= MAX_IMAGE_DIM` (`1600px`), encoded as WebP (`q=82`). Animated GIFs stay GIF when within size limit. |
| **Voice (`.oga`) & non-MP3 audio** | Transcoded via `ffmpeg` to MP3 (`audio/mpeg`, 96 kbps). Avoids Atoll rejecting Ogg headers sniffed as `application/ogg` by Go's `http.DetectContentType`. Preserves `performer - title` alt text. |
| **Video / Animation / Video Note** | Uploaded directly if MP4/WebM and `<= MAX_VIDEO_MB` (`5 MB`). Larger/unavailable files upload a WebP thumbnail (including `t.me/s/` poster thumbs) plus a fallback link. |
| **Polls / Venues / Locations** | Rendered as Markdown `**Poll:**` option lists, venue name/address, and OpenStreetMap links. Contacts keep only the display name (phone numbers omitted). |
| **Stickers** | Animated `.tgs` stickers are skipped (emoji kept if standalone). Static `.webp`/`.webm` skipped unless `SYNC_STICKERS=true`. |
| **Non-media documents** (PDF, ZIP, …) | Never downloaded or uploaded; recorded as a clean filename note + fallback link. |

*(Known GFM limits on Atoll: underline renders as plain text, and `||spoiler||` text is emitted literally because Atoll's `goldmark` GFM renderer does not mask spoilers.)*

---

## Backfill Existing History

```bash
# 1. Verify connectivity, ffmpeg, and SQLite
tg-atoll-bridge check

# 2. Preview 10 posts without writing anything
tg-atoll-bridge backfill-web --dry-run --limit 10

# 3. Trial 5 posts, then run the full idempotent migration
tg-atoll-bridge backfill-web --limit 5
tg-atoll-bridge backfill-web

# 4. Optional: later upgrade media in place from Telegram Desktop result.json
tg-atoll-bridge backfill-export ./export/result.json --update-existing
```

**Using Docker Compose?** Prefix any subcommand with `docker compose run --rm`:

```bash
docker compose run --rm tg-atoll-bridge check
docker compose run --rm tg-atoll-bridge backfill-web --dry-run --limit 10
```

### Auto-Backfill on First Start (Optional)

For Docker / GitOps deployments, set `AUTO_BACKFILL_ON_START=web` to run an idempotent `t.me/s/<channel>` backfill once **before** live polling begins (tracked via `initial_backfill_done` in `bridge.db`). Subsequent restarts skip it automatically, and `SIGTERM` interrupts cleanly so the next start resumes with zero duplicates. Optional throttles/bounds: `AUTO_BACKFILL_DELAY` (`0.8`), `AUTO_BACKFILL_MIN_ID`, and `AUTO_BACKFILL_LIMIT` (newest `N` posts).

Cross-source migrations (`backfill-web` ↔ `backfill-export`) check **any** album message ID in `bridge.db` and back up lost-DB reconciliation with exact → stripped plain-text → unique-timestamp matching. Reconciled rows leave `content_hash` / `media_fingerprint` blank so plain reruns skip while `--update-existing` can still upgrade media in place.

## Configuration

All commands automatically load `.env` from the current directory (without overriding existing environment variables); pass `--env-file <path>` to pick another file. See [`.env.example`](./.env.example) for every option.

| Variable | Required | Description |
| --- | --- | --- |
| `ATOLL_BASE_URL` | Yes | Base URL of your Atoll instance (e.g. `https://atoll.example.com`). |
| `ATOLL_TOKEN` | Yes | Dedicated revocable Atoll API token. |
| `TELEGRAM_CHANNEL_USERNAME` | Yes | Public Telegram channel username (without `@`). |
| `TELEGRAM_BOT_TOKEN` | Live mode | Bot token from `@BotFather` (optional for backfill-only commands). |
| `OWNER_TELEGRAM_USER_ID` | Optional | Numeric Telegram user ID to enable private DM notifications and replies. |
| `PUBLIC_MIRROR_BASE_URL` | Optional | Web mirror base URL used for fallback links (`<base>/posts/<id>`) and internal link matching. |
| `AUTO_BACKFILL_ON_START` | Optional | Set to `web` to run one-time idempotent history backfill before live polling (`false` by default). |
| `SKIP_HASHTAGS` | Optional | Comma-separated opt-out tags (default `#nosync,#tgonly`). |

## CLI Reference

| Command | Description |
| --- | --- |
| `tg-atoll-bridge init [--docker] [--force]` | Interactive wizard that writes a private `0600` `.env` (and hardened `docker-compose.yml` with `--docker`). |
| `tg-atoll-bridge check` | Verify config, Atoll API, Telegram Bot API, `ffmpeg`, and SQLite access. |
| `tg-atoll-bridge run` | Run the live channel sync daemon and optional Atoll notification poller. |
| `tg-atoll-bridge backfill-web [options]` | Idempotently backfill from public `https://t.me/s/<channel>`. Options: `--dry-run`, `--estimate-media`, `--limit N`, `--min-id N`, `--max-id N`, `--delay SEC`, `--no-reconcile`, `--update-existing`. |
| `tg-atoll-bridge backfill-export <result.json> [options]` | Idempotently backfill from a Telegram Desktop `result.json` export with the same options. |
| `tg-atoll-bridge reconcile` | Fetch Atoll `post_list` and report reconciliation coverage. |
| `tg-atoll-bridge status` | Show local SQLite sync counts and polling cursors. |

## Security Notes

- **Dedicated revocable token** — Create a separate Atoll API token for the bridge (Atoll treats bearer tokens identically to owner sessions).
- **Strict owner DM check** — Messages from anyone other than `OWNER_TELEGRAM_USER_ID` are silently ignored.
- **Hardened container** — Runs as non-root UID `10001` with `cap_drop: [ALL]`, `read_only: true`, `tmpfs: [/tmp]`, `no-new-privileges:true`, egress-only networking, and zero published ports. Pin images by `@sha256` digest in production.
- **Private local state** — `.env`, `*.db`, and `result.json` are excluded in `.gitignore`.

## Development

See [`AGENTS.md`](./AGENTS.md) for architecture boundaries and contributor invariants.

```bash
uv sync --dev
uv run ruff check src tests
uv run pytest -m "not e2e" -q   # unit tests only
uv run pytest -v                # full suite incl. E2E (requires ffmpeg and openssl)
```

## License

MIT — see [LICENSE](./LICENSE).
