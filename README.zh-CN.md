<h1 align="center">tg-atoll-bridge</h1>

<p align="center">继续用 Telegram 记录，把数据主权与去中心化社交交给 Atoll。</p>

<p align="center">
  <a href="./README.md">English</a> · <strong>简体中文</strong>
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
    <img src="./assets/hero-light.svg" alt="tg-atoll-bridge 架构图：Telegram Channel 单向向 Bridge 发送 posts 并发布到 Atoll，Atoll 提醒经 Bridge 以 TG alert 推给 Telegram Bot DM，DM reply 直接回复回 Atoll" width="100%">
  </picture>
</p>

`tg-atoll-bridge` 是一个轻量级单向桥接器：把你的 Telegram 公开频道单向镜像到 [**Atoll**](https://atoll.land) 实例，内置幂等历史迁移、智能媒体转码（WebP / MP3）、零公网入站端口，以及 **Atoll → Telegram Bot DM 直接回复**闭环。

> **为什么不做双向同步？** Telegram 频道是 `1 → N` 单向广播流，Atoll 是 `M ↔ N` 去中心化社交网络。强行双向同步只会把脱离上下文的回复塞满你的频道。单写者 + 私聊 Reply，让广播保持纯粹、互动随时直达。

---

## 60 秒快速上手

### 给人用：一行命令

**使用 Docker（宿主机无需安装 Python 或 `ffmpeg`）：**

```bash
docker run --rm -it -u "$(id -u):$(id -g)" -v "$PWD:/work" -w /work ghcr.io/tianshanghong/tg-atoll-bridge:latest init --docker
```

**使用 `uv`（持久安装 `tg-atoll-bridge` 到 `$PATH`；语音/音频转码需本机装有 `ffmpeg`）：**

```bash
uv tool install git+https://github.com/tianshanghong/tg-atoll-bridge && tg-atoll-bridge init
```

交互式向导会隐藏密钥输入，自动生成 `chmod 600` 的 `.env`（加 `--docker` 时同步生成加固版 `docker-compose.yml`），并在结束时打印后续步骤（`check`、`backfill-web --dry-run --limit 10`、全量回填以及 `docker compose up -d` / `run`）。

> 开始前只需准备两个值：在 `@BotFather` 创建 Bot（拉进你的公开频道设为管理员，只读即可），并在 Atoll 设置页创建一个独立可吊销的 API Token。

### 给 AI Agent 用：复制一段 Prompt

直接粘贴给 **Claude Code**、**Codex**、**Antigravity** 或 **Cursor**（完整中英文版本见 [`AGENT_PROMPT.md`](./AGENT_PROMPT.md)）：

```text
帮我部署并配置 tg-atoll-bridge（https://github.com/tianshanghong/tg-atoll-bridge），把我的 Telegram 公开频道单向同步到我的 Atoll 实例，并可选开启 Atoll 通知私聊推送与直接回复。先只询问我缺失的信息（Atoll 地址、频道用户名、uv 还是 Docker Compose、是否开启私聊回复、历史回填范围）。绝不打印、回显或提交 Token、.env 或 bridge.db。使用 `tg-atoll-bridge init` 生成 chmod 600 的 .env（Docker 运行请加 `-u "$(id -u):$(id -g)"`），先跑 `check` 验证连通性，历史迁移前先跑 `backfill-web --dry-run --limit 10` 让我确认，Docker 部署请沿用加固版 docker-compose.example.yml（零开放端口）。
```

---

## 核心亮点：不离开 Telegram 的私聊互动闭环

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/dm-loop-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/dm-loop-light.svg">
    <img src="./assets/dm-loop-light.svg" alt="Telegram Bot DM 私聊回复闭环，直接回到对应 Atoll 对话串" width="100%">
  </picture>
</p>

- **公开频道零污染**：回复、引用、提及、点赞、关注和群组邀请只推送到 `OWNER_TELEGRAM_USER_ID` 的私聊 DM。
- **直接 Reply 就能回**：在 Telegram 私聊里直接引用回复任意可回复的通知消息（支持文字、图片、局部划词引用和站内旧帖链接），自动以 `rel: "reply"` 发回对应的 Atoll 对话串。
- **首次启动不刷屏**：第一次上线会静默记录已有通知，只推送之后的新动态。
- **严格主人白名单**：任何非 `OWNER_TELEGRAM_USER_ID` 的私聊消息都会被静默丢弃。

---

## 核心特性

- **双源幂等历史迁移**：既支持 `backfill-web`（直接抓公开 `https://t.me/s/<channel>`，无需安装 Telegram Desktop），也支持 `backfill-export`（导入 Desktop `result.json` 获取高清原图与受限文件），重复运行绝不重复发帖。
- **局部引用与站内旧帖卡片**：自动把 Telegram 局部划词引用（`quote` / `reply_to_quote`）转为正文顶部的 Markdown `> ` 引用块；正文指向本频道或镜像域名旧帖的链接会反查 SQLite 改写为 Atoll URL，并优先作为主 `rel: "quote"` 站内引用卡片（排在外链卡片之前）。
- **防丢消息 & 编辑不丢图**：SQLite `WAL` 映射全部 `tg_msg_id → atoll_url`（包含相册内所有消息 ID）；Atoll 5xx 故障或相册防抖未落盘期间保持 polling 水位不前进；编辑相册文案时保留全部现有附件，单图改文案复用已上传媒体 ID（基于稳定的 `file_unique_id`）。
- **精确 UTF-16 格式转换**：按 Telegram 官方 UTF-16 偏移量转换 `entities` / `caption_entities`，中文和 Emoji 永不错位，自动外移 CommonMark 边界空白并动态转义含反引号的代码块；避免 `#hashtag`、`@mention`、`mailto:`、`tel:` 误生成引用卡片。
- **结构化消息 & 过滤标签**：支持外部频道回复（`external_reply`）、带来源链接的转发头（本频道转发同步挂 `quote` 卡片）、带选项的投票以及带 OpenStreetMap 链接的地点信息；正文带 `#nosync` 或 `#tgonly`（可配置）自动跳过同步。
- **零公网入站端口**：纯出站 Bot API long polling，轻松放进隔离的 `egress` Docker 网络，无需反代或暴露端口。

## 媒体格式与转码策略

Atoll 通过内容嗅探校验上传格式（仅接受 `jpeg`、`png`、`gif`、`webp`、`mp4`、`webm`、`mp3`、`wav`、`audio/ogg`）。

| Telegram 媒体 | 处理方式 |
| --- | --- |
| **图片 / 图片类文件** | 自动修正 EXIF 方向、等比缩放至 `<= MAX_IMAGE_DIM`（默认 `1600px`）、转 WebP（`q=82`）；体积达标的动图保留 GIF。 |
| **语音（`.oga`）/ 非 MP3 音频** | 强制通过 `ffmpeg` 转码为 MP3（`audio/mpeg`, 96 kbps），规避 Go `http.DetectContentType` 将 Ogg 嗅探为 `application/ogg` 导致 Atoll 拒收的坑；音频保留 `performer - title` 元信息。 |
| **视频 / 动图 / 圆视频** | MP4/WebM 且 `<= MAX_VIDEO_MB`（默认 `5 MB`）直接上传；超出或受限时传 WebP 封面图（含 `t.me/s/` 封面图）+ 原帖链接兜底。 |
| **投票 / 地点 / 联系人** | 渲染为 `**Poll:**` 选项列表、地点名称/地址与 OpenStreetMap 链接；联系人仅保留姓名（丢弃手机号保护隐私）。 |
| **贴纸（Sticker）** | 动态 `.tgs` 始终跳过（纯贴纸保留 emoji）；静态 `.webp`/`.webm` 默认跳过（`SYNC_STICKERS=true` 可开启）。 |
| **非媒体文档**（PDF、ZIP 等） | 跳过下载与上传，仅在正文记录文件名与原帖回链。 |

*(Atoll 端 GFM 已知限制：下划线保留纯文本，`\|\|spoiler\|\|` 会原样显示竖线，因 Atoll 的 `goldmark` GFM 渲染器不支持剧透遮罩。)*

---

## 历史回填示例

```bash
# 1. 检查配置、ffmpeg、SQLite、Atoll 与 Bot 连通性
tg-atoll-bridge check

# 2. 预览前 10 条（零写入）
tg-atoll-bridge backfill-web --dry-run --limit 10

# 3. 先试导 5 条确认效果，再跑全量幂等迁移
tg-atoll-bridge backfill-web --limit 5
tg-atoll-bridge backfill-web

# 4. 可选：后续拿到 Telegram Desktop result.json 后原地无损升级媒体
tg-atoll-bridge backfill-export ./export/result.json --update-existing
```

**使用 Docker Compose？** 在任意子命令前加上 `docker compose run --rm` 即可：

```bash
docker compose run --rm tg-atoll-bridge check
docker compose run --rm tg-atoll-bridge backfill-web --dry-run --limit 10
```

### 首次启动自动幂等回填（可选）

对于 Docker / GitOps 一键部署，可设置 `AUTO_BACKFILL_ON_START=web`：容器首次启动会在开启实时轮询**之前**串行完成一次幂等 `t.me/s/<channel>` 历史回填，并在 `bridge.db` 写入 `initial_backfill_done` 标记。后续重启自动跳过；中途收到 `SIGTERM` 会优雅退出，下次启动自动从断点续传且零重复。可选参数：`AUTO_BACKFILL_DELAY`（默认 `0.8` 秒）、`AUTO_BACKFILL_MIN_ID`、`AUTO_BACKFILL_LIMIT`（最新 `N` 条）。

跨源迁移（`backfill-web` ↔ `backfill-export`）会匹配相册内**任意**一个已记录的 `tg_msg_id` 并补齐缺失的 sibling 映射；即使丢失 `bridge.db`，也会按「精确匹配 → 去格式纯文本 → 唯一秒级时间戳」三级对账，且对账补录的行留空 `content_hash`/`media_fingerprint`，保证普通重跑跳过、`--update-existing` 仍可原地升级高清媒体。

## 常用环境变量

所有命令都会自动加载当前目录的 `.env`（不会覆盖已有环境变量）；也可以通过 `--env-file <path>` 指定配置文件。完整配置项见 [`.env.example`](./.env.example)。

| 变量名 | 必填 | 说明 |
| --- | --- | --- |
| `ATOLL_BASE_URL` | 是 | Atoll 实例地址（如 `https://atoll.example.com`）。 |
| `ATOLL_TOKEN` | 是 | 独立、可随时吊销的 Atoll API Token。 |
| `TELEGRAM_CHANNEL_USERNAME` | 是 | Telegram 公开频道用户名（不含 `@`）。 |
| `TELEGRAM_BOT_TOKEN` | 实时模式 | `@BotFather` 创建的 Bot Token（仅回填可留空）。 |
| `OWNER_TELEGRAM_USER_ID` | 可选 | 填写主人数字 ID 后开启私聊通知与 Reply 回复闭环。 |
| `PUBLIC_MIRROR_BASE_URL` | 可选 | 公开镜像站点地址，用于兜底回链（`<base>/posts/<id>`）与站内旧帖识别。 |
| `AUTO_BACKFILL_ON_START` | 可选 | 设为 `web` 时在首次启动实时轮询前自动幂等回填（默认 `false`）。 |
| `SKIP_HASHTAGS` | 可选 | 跳过同步的标签列表（默认 `#nosync,#tgonly`）。 |

## CLI 命令一览

| 命令 | 说明 |
| --- | --- |
| `tg-atoll-bridge init [--docker] [--force]` | 交互式向导，生成 `0600` 权限 `.env`（加 `--docker` 同时生成加固版 `docker-compose.yml`）。 |
| `tg-atoll-bridge check` | 检查配置、Atoll API、Telegram Bot API、`ffmpeg` 和 SQLite。 |
| `tg-atoll-bridge run` | 启动频道实时同步与可选 Atoll 通知轮询守护进程。 |
| `tg-atoll-bridge backfill-web [options]` | 从公开 `https://t.me/s/<channel>` 幂等回填历史（支持 `--dry-run`、`--estimate-media`、`--limit`、`--min-id`、`--max-id`、`--delay`、`--no-reconcile`、`--update-existing`）。 |
| `tg-atoll-bridge backfill-export <result.json> [options]` | 从 Telegram Desktop `result.json` 幂等回填历史（选项同上）。 |
| `tg-atoll-bridge reconcile` | 拉取 Atoll `post_list` 并汇报对账覆盖情况。 |
| `tg-atoll-bridge status` | 查看本地 SQLite 同步数量与游标状态。 |

## 安全说明

- **独立可吊销 Token**：为桥接器单独创建 Atoll Token（Atoll 当前将 Bearer Token 视为完整 owner 会话）。
- **严格主人白名单**：非 `OWNER_TELEGRAM_USER_ID` 的私聊消息一律静默忽略。
- **容器加固**：以非 root UID `10001` 运行，默认启用 `cap_drop: [ALL]`、`read_only: true`、`tmpfs: [/tmp]`、`no-new-privileges:true`、仅 `egress` 网络、零端口暴露；生产环境请固定 `@sha256` 镜像 digest。
- **隐私隔离**：`.env`、`*.db`、`result.json` 均已加入 `.gitignore`。

## 本地开发与测试

架构边界与开发不变量详见 [`AGENTS.md`](./AGENTS.md)。

```bash
uv sync --dev
uv run ruff check src tests
uv run pytest -m "not e2e" -q   # 仅跑单元测试
uv run pytest -v                # 全量测试（含 E2E，需本机装有 ffmpeg 和 openssl）
```

## 开源协议

MIT — 见 [LICENSE](./LICENSE)。
