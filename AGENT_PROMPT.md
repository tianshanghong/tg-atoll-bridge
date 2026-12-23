# AI Agent Setup Prompt for `tg-atoll-bridge`

Copy either prompt below and paste it into **Claude Code**, **Codex**, **Antigravity**, **Cursor**, or any coding agent with terminal access.

---

## English Prompt

```text
Set up tg-atoll-bridge (https://github.com/tianshanghong/tg-atoll-bridge) for me to bridge my public Telegram channel one-way to my Atoll instance, with optional Atoll notification DMs and direct reply support.

Follow these rules strictly:
1. Ask me only for missing info before acting:
   - My Atoll base URL (e.g. https://atoll.example.com)
   - My public Telegram channel username (without @)
   - Deployment mode: local CLI (`uv`) or Docker Compose (hardened, no open ports)
   - Whether to enable owner DM notifications & direct replies
   - Backfill scope: dry-run preview first, sample 5 posts, full backfill from t.me/s/, Desktop result.json, or skip history
2. Secret hygiene:
   - NEVER ask me to paste API tokens in plain logs/commits, and never print, echo, or commit `.env` or `bridge.db`.
   - Guide me to create a Telegram bot via @BotFather (add it as channel admin), generate a dedicated revocable Atoll token, and send `/start` once to the bot if DM notifications are enabled.
   - Generate `.env` with `chmod 600` (using `uv tool install git+https://github.com/tianshanghong/tg-atoll-bridge && tg-atoll-bridge init`, or `docker run --rm -it -u "$(id -u):$(id -g)" -v "$PWD:/work" -w /work ghcr.io/tianshanghong/tg-atoll-bridge:latest init --docker`), keeping secrets out of shell history and git.
3. Verify step-by-step:
   - Run `tg-atoll-bridge check` (or `docker compose run --rm tg-atoll-bridge check`) to confirm ffmpeg, SQLite, Atoll API, and Telegram Bot API.
   - If backfilling, run `backfill-web --dry-run --limit 10` first, then show me the summary before running `--limit 5` or full backfill (for GitOps/Docker deployments, `AUTO_BACKFILL_ON_START=web` is also available to run one-time idempotent backfill before live polling).
   - For Docker, use the hardened `docker-compose.example.yml` (`cap_drop: [ALL]`, `read_only: true`, `tmpfs: [/tmp]`, `no-new-privileges:true`, egress-only network, zero published ports) and remind me to pin the image by `@sha256` digest in production.
4. Confirm live status by running `tg-atoll-bridge status` (and asking me to send `/status` to the bot if DM mode is enabled).
```

---

## 简体中文 Prompt

```text
帮我部署并配置 tg-atoll-bridge（https://github.com/tianshanghong/tg-atoll-bridge），把我的 Telegram 公开频道单向同步到我的 Atoll 实例，并可选开启 Atoll 通知私聊推送与直接回复。

请严格按以下要求执行：
1. 先只询问我缺失的信息：
   - Atoll 站点地址（如 https://atoll.example.com）
   - Telegram 公开频道用户名（不含 @）
   - 运行方式：本地 `uv` 还是 Docker Compose（无公网端口加固配置）
   - 是否开启 Atoll 通知私聊推送 + 在 TG 私聊直接 Reply 回复对方
   - 历史回填方式：先 `--dry-run` 预览、试导 5 条、全量从 `t.me/s/` 抓取、导入 Desktop `result.json`，还是暂不迁移历史
2. 密钥安全：
   - 绝不打印、回显或提交 `.env` 和 `bridge.db`。
   - 指导我在 `@BotFather` 创建 Bot（拉进频道设为管理员）、在 Atoll 设置页生成一个独立可吊销的 Token；如果开启私聊通知，提醒我先给 Bot 发一次 `/start`。
   - 用 `uv tool install git+https://github.com/tianshanghong/tg-atoll-bridge && tg-atoll-bridge init`（或 `docker run --rm -it -u "$(id -u):$(id -g)" -v "$PWD:/work" -w /work ghcr.io/tianshanghong/tg-atoll-bridge:latest init --docker`）生成权限为 `chmod 600` 的 `.env`。
3. 分步验证：
   - 先运行 `tg-atoll-bridge check`（Docker 下为 `docker compose run --rm tg-atoll-bridge check`），确认 `ffmpeg`、SQLite、Atoll API、Telegram Bot API 全部通过。
   - 如果迁移历史，先跑 `backfill-web --dry-run --limit 10` 给我看预览，确认后再跑 `--limit 5` 或全量回填（Docker/GitOps 也可设置 `AUTO_BACKFILL_ON_START=web` 在首次轮询前自动幂等回填）。
   - 如果用 Docker，沿用 `docker-compose.example.yml` 的加固策略（`cap_drop: [ALL]`、`read_only: true`、`tmpfs: [/tmp]`、`no-new-privileges:true`、仅 `egress` 网络、零端口暴露），并提醒生产环境固定 `@sha256` digest。
4. 最后运行 `tg-atoll-bridge status` 确认状态（开启私聊时让我给 Bot 发 `/status` 验证）。
```
