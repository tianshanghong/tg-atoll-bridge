from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from urllib.parse import urlparse

from bs4 import BeautifulSoup, NavigableString, Tag

_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")
_HASHTAG_RE = re.compile(r"(?<!\w)#[^\s#.,;:!?()\[\]{}\"'<>`*~]+", re.UNICODE)
_BACKTICK_RUN_RE = re.compile(r"`+")
_ATOLL_POST_PATH_RE = re.compile(r"^/posts/[A-Za-z0-9_-]{1,64}$")
_DOMAIN_MENTION_RE = re.compile(
    r"^@((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63})$",
    re.IGNORECASE,
)

# Closing/opening order priorities for nested entities sharing boundaries.
_ENTITY_PRIORITY = {
    "pre": 0,
    "blockquote": 1,
    "expandable_blockquote": 1,
    "text_link": 2,
    "bold": 3,
    "italic": 4,
    "strikethrough": 5,
    "spoiler": 6,
    "code": 7,
}

_INLINE_EMPHASIS_TYPES = {"bold", "italic", "strikethrough", "text_link"}
_BLOCKQUOTE_TYPES = {"blockquote", "expandable_blockquote"}


def _max_backtick_run(text: str) -> int:
    runs = _BACKTICK_RUN_RE.findall(text)
    return max((len(r) for r in runs), default=0)


def _inline_code_delim(text: str) -> tuple[str, str]:
    delim = "`" * (_max_backtick_run(text) + 1)
    needs_pad = bool(text) and (
        text.startswith("`") or text.endswith("`") or (text.startswith(" ") and text.endswith(" ") and text.strip())
    )
    return delim, (" " if needs_pad else "")


def _code_fence(text: str) -> str:
    return "`" * max(3, _max_backtick_run(text) + 1)


def _wrap_inline(inner: str, marker: str) -> str:
    if not inner:
        return ""
    stripped = inner.strip()
    if not stripped:
        return inner
    lead = inner[: len(inner) - len(inner.lstrip())]
    trail = inner[len(inner.rstrip()) :]
    return f"{lead}{marker}{stripped}{marker}{trail}"


def format_blockquote(markdown: str) -> str:
    cleaned = markdown.strip()
    if not cleaned:
        return ""
    lines = cleaned.splitlines()
    return "\n".join(f"> {line}" if line else ">" for line in lines)


def _is_own_atoll_post_url(url: str, atoll_base_url: str | None) -> bool:
    if not atoll_base_url:
        return False
    base = urlparse(atoll_base_url.strip().rstrip("/"))
    if base.scheme not in {"http", "https"} or not base.hostname:
        return False
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    if parsed.hostname.lower() != base.hostname.lower():
        return False
    path = parsed.path
    base_path = base.path.rstrip("/")
    if base_path:
        if not path.startswith(base_path):
            return False
        path = path[len(base_path) :]
    return _ATOLL_POST_PATH_RE.match(path.rstrip("/")) is not None


def _is_external_quote_candidate(
    url: str,
    *,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
    atoll_base_url: str | None = None,
) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    if _is_own_atoll_post_url(url, atoll_base_url):
        return True
    host = parsed.hostname.lower()
    if own_domains and host in own_domains:
        return False
    if channel_username and host in {"t.me", "telegram.me"}:
        path = parsed.path.lstrip("/")
        if path.lower().startswith("s/"):
            path = path[2:]
        ch = channel_username.lstrip("@").lower()
        if path.lower().startswith(ch + "/") or path.lower() == ch:
            return False
    return True


def _clean_url(url: str) -> str:
    return url.rstrip(".,;:!?)")


def extract_channel_post_links(
    urls: Iterable[str],
    *,
    channel_username: str | None = None,
    mirror_base_url: str | None = None,
) -> list[tuple[str, int]]:
    ch = channel_username.strip().lstrip("@").lower() if channel_username else ""
    mirror_host = ""
    mirror_prefix = ""
    if mirror_base_url:
        mp = urlparse(mirror_base_url.strip().rstrip("/"))
        mirror_host = (mp.hostname or "").lower()
        mirror_prefix = mp.path.rstrip("/")

    results: list[tuple[str, int]] = []
    seen: set[str] = set()
    for raw in urls:
        cleaned = _clean_url(str(raw).strip())
        if not cleaned or cleaned in seen:
            continue
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        host = parsed.hostname.lower()
        msg_id: int | None = None

        if ch and host in {"t.me", "telegram.me"}:
            path = parsed.path.lstrip("/")
            if path.lower().startswith("s/"):
                path = path[2:]
            m = re.match(rf"^{re.escape(ch)}/(\d+)(?:/|$)", path, re.IGNORECASE)
            if m:
                msg_id = int(m.group(1))
        elif mirror_host and host == mirror_host:
            path = parsed.path
            if mirror_prefix:
                if not path.startswith(mirror_prefix):
                    continue
                path = path[len(mirror_prefix) :]
            m = re.match(r"^/(?:posts/)?(\d+)(?:/|$)", path)
            if m:
                msg_id = int(m.group(1))

        if msg_id is not None:
            seen.add(cleaned)
            results.append((cleaned, msg_id))
    return results


def rewrite_markdown_urls(markdown: str, replacements: dict[str, str]) -> str:
    if not markdown or not replacements:
        return markdown
    out = markdown
    for old_url in sorted(replacements, key=len, reverse=True):
        new_url = replacements[old_url]
        if not old_url or old_url == new_url:
            continue
        pattern = re.compile(re.escape(old_url) + r"(?=$|[\s)\]>.,;:!?\"'])")
        out = pattern.sub(lambda _m, rep=new_url: rep, out)
    return out


def extract_quote_url(
    candidates: Iterable[str],
    *,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
    atoll_base_url: str | None = None,
) -> str | None:
    for raw in candidates:
        url = _clean_url(raw.strip())
        if _is_external_quote_candidate(
            url,
            own_domains=own_domains,
            channel_username=channel_username,
            atoll_base_url=atoll_base_url,
        ):
            return url
    return None


def extract_hashtags(text: str) -> list[str]:
    tags: list[str] = []
    for match in _HASHTAG_RE.findall(text):
        lower = match.lower()
        if lower not in tags:
            tags.append(lower)
    return tags


def should_skip_post(hashtags: Iterable[str], skip_hashtags: Iterable[str]) -> bool:
    skip_set = {t.lower() for t in skip_hashtags}
    if not skip_set:
        return False
    return any(t.lower() in skip_set for t in hashtags)


def _format_entity_open(entity: dict) -> str:
    etype = entity.get("type", "")
    if etype == "bold":
        return "**"
    if etype == "italic":
        return "*"
    if etype == "strikethrough":
        return "~~"
    if etype == "code":
        return f"{entity.get('_delim', '`')}{entity.get('_pad', '')}"
    if etype == "pre":
        lang = str(entity.get("language") or "").strip()
        fence = str(entity.get("_fence") or "```")
        return f"{fence}{lang}\n"
    if etype in _BLOCKQUOTE_TYPES:
        return "\n> "
    if etype == "text_link":
        return "["
    if etype == "spoiler":
        return "||"
    return ""


def _format_entity_close(entity: dict) -> str:
    etype = entity.get("type", "")
    if etype == "bold":
        return "**"
    if etype == "italic":
        return "*"
    if etype == "strikethrough":
        return "~~"
    if etype == "code":
        return f"{entity.get('_pad', '')}{entity.get('_delim', '`')}"
    if etype == "pre":
        fence = str(entity.get("_fence") or "```")
        return f"\n{fence}"
    if etype in _BLOCKQUOTE_TYPES:
        return "\n"
    if etype == "text_link":
        href = str(entity.get("url") or entity.get("href") or "").strip()
        return f"]({href})" if href else "]"
    if etype == "spoiler":
        return "||"
    return ""


def _utf16_slice(raw: bytes, start_units: int, end_units: int) -> str:
    return raw[start_units * 2 : end_units * 2].decode("utf-16-le")


def _is_atoll_domain_mention_link(text: str, href: str) -> bool:
    if not text or not href:
        return False
    m = _DOMAIN_MENTION_RE.match(text.strip())
    if not m:
        return False
    parsed = urlparse(href.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    if parsed.hostname.lower() != m.group(1).lower():
        return False
    return parsed.path in {"", "/"} and not parsed.query and not parsed.fragment


def _collect_entity_urls(
    text: str,
    entities: list[dict] | None = None,
    *,
    extra_urls: Iterable[str] = (),
) -> list[str]:
    # Explicit preview / external-reply URLs take precedence over body links.
    urls = [str(u).strip() for u in extra_urls if str(u).strip()]
    if text:
        raw = text.encode("utf-16-le")
        total_units = len(raw) // 2
        for ent in entities or []:
            etype = str(ent.get("type", ""))
            offset = int(ent.get("offset", 0))
            length = int(ent.get("length", 0))
            if length <= 0 or offset < 0 or offset >= total_units:
                continue
            end = min(offset + length, total_units)
            if etype == "text_link":
                href = str(ent.get("url") or ent.get("href") or "").strip()
                if href and not _is_atoll_domain_mention_link(_utf16_slice(raw, offset, end), href):
                    urls.append(href)
            elif etype == "url":
                urls.append(_utf16_slice(raw, offset, end).strip())
        urls.extend(_URL_RE.findall(text))
    return urls


def extract_all_urls_from_entities(
    text: str,
    entities: list[dict] | None = None,
    *,
    extra_urls: Iterable[str] = (),
) -> list[str]:
    return _collect_entity_urls(text, entities, extra_urls=extra_urls)


def entities_to_markdown(
    text: str,
    entities: list[dict] | None = None,
    *,
    extra_urls: Iterable[str] = (),
    skip_quote: bool = False,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
    atoll_base_url: str | None = None,
) -> tuple[str, str | None, list[str]]:
    """Convert Telegram text + UTF-16 offset entities into Markdown.

    Returns ``(markdown, quote_url, hashtags)``.
    """
    if not text:
        quote_url = (
            None
            if skip_quote
            else extract_quote_url(
                extra_urls,
                own_domains=own_domains,
                channel_username=channel_username,
                atoll_base_url=atoll_base_url,
            )
        )
        return "", quote_url, []

    raw = text.encode("utf-16-le")
    total_units = len(raw) // 2

    url_candidates = _collect_entity_urls(text, entities, extra_urls=extra_urls)
    hashtags: list[str] = []

    supported: list[dict] = []
    for ent in entities or []:
        etype = str(ent.get("type", ""))
        offset = int(ent.get("offset", 0))
        length = int(ent.get("length", 0))
        if length <= 0 or offset < 0 or offset >= total_units:
            continue
        end = min(offset + length, total_units)
        slice_text = _utf16_slice(raw, offset, end)

        if etype == "hashtag":
            tag = slice_text.strip().lower()
            if tag and tag not in hashtags:
                hashtags.append(tag)

        if etype == "text_link":
            href = str(ent.get("url") or ent.get("href") or "").strip()
            if _is_atoll_domain_mention_link(slice_text, href):
                continue

        if etype in _ENTITY_PRIORITY:
            adj_offset, adj_end = offset, end
            if etype in _INLINE_EMPHASIS_TYPES:
                lead = len(slice_text) - len(slice_text.lstrip())
                trail = len(slice_text) - len(slice_text.rstrip())
                if lead:
                    adj_offset += len(slice_text[:lead].encode("utf-16-le")) // 2
                if trail:
                    adj_end -= len(slice_text[-trail:].encode("utf-16-le")) // 2
                if adj_offset >= adj_end:
                    continue
            item = dict(ent)
            item["offset"] = adj_offset
            item["end"] = adj_end
            if etype == "code":
                delim, pad = _inline_code_delim(slice_text)
                item["_delim"] = delim
                item["_pad"] = pad
            elif etype == "pre":
                item["_fence"] = _code_fence(slice_text)
            supported.append(item)

    for tag in extract_hashtags(text):
        if tag not in hashtags:
            hashtags.append(tag)

    # Render using boundary events so UTF-16 offsets stay exact for CJK + emojis.
    if not supported:
        md = text.strip()
    else:
        opens: dict[int, list[dict]] = {}
        closes: dict[int, list[dict]] = {}
        boundaries: set[int] = {0, total_units}

        for ent in supported:
            s, e = ent["offset"], ent["end"]
            opens.setdefault(s, []).append(ent)
            closes.setdefault(e, []).append(ent)
            boundaries.add(s)
            boundaries.add(e)

        # Build event-based stack so overlapping tags close cleanly without crossing.
        sorted_bounds = sorted(boundaries)
        out: list[str] = []
        active: list[dict] = []
        trim_next_space = False

        for idx, pos in enumerate(sorted_bounds):
            if pos in closes:
                to_close = {id(e) for e in closes[pos]}
                reopen: list[dict] = []
                while active and to_close:
                    top = active.pop()
                    out.append(_format_entity_close(top))
                    if top["type"] in _BLOCKQUOTE_TYPES:
                        trim_next_space = True
                    if id(top) in to_close:
                        to_close.remove(id(top))
                    else:
                        reopen.append(top)
                for item in reversed(reopen):
                    out.append(_format_entity_open(item))
                    active.append(item)

            if pos in opens:
                # Skip entities wrapped inside pre/code blocks.
                in_code = any(a.get("type") in {"pre", "code"} for a in active)
                items = sorted(
                    opens[pos],
                    key=lambda e: (_ENTITY_PRIORITY.get(e["type"], 99), -(e["end"] - e["offset"])),
                )
                for item in items:
                    if in_code:
                        continue
                    out.append(_format_entity_open(item))
                    active.append(item)
                    trim_next_space = False

            if idx + 1 < len(sorted_bounds):
                nxt = sorted_bounds[idx + 1]
                chunk = _utf16_slice(raw, pos, nxt)
                if trim_next_space:
                    chunk = chunk.lstrip(" \t")
                    trim_next_space = False
                if any(a.get("type") in _BLOCKQUOTE_TYPES for a in active):
                    chunk = chunk.replace("\n", "\n> ")
                out.append(chunk)

        while active:
            out.append(_format_entity_close(active.pop()))

        md = "".join(out).strip()

    md = re.sub(r"\n{3,}", "\n\n", md)
    quote_url = (
        None
        if skip_quote
        else extract_quote_url(
            url_candidates,
            own_domains=own_domains,
            channel_username=channel_username,
            atoll_base_url=atoll_base_url,
        )
    )
    return md, quote_url, hashtags


def _desktop_parts_to_text_entities(
    text_field: object,
    text_entities: list[dict] | None = None,
) -> tuple[str, list[dict]]:
    parts: list[dict] = []
    if isinstance(text_entities, list) and text_entities:
        parts = [p for p in text_entities if isinstance(p, dict)]
    elif isinstance(text_field, list):
        for item in text_field:
            if isinstance(item, str):
                parts.append({"type": "plain", "text": item})
            elif isinstance(item, dict):
                parts.append(item)
    elif isinstance(text_field, str):
        parts = [{"type": "plain", "text": text_field}]

    if not parts:
        return "", []

    buf: list[str] = []
    entities: list[dict] = []
    offset_units = 0

    for part in parts:
        piece = str(part.get("text", ""))
        ptype = str(part.get("type", "plain"))
        units = len(piece.encode("utf-16-le")) // 2
        buf.append(piece)
        if ptype != "plain" and units > 0:
            ent: dict = {"type": ptype, "offset": offset_units, "length": units}
            if part.get("href"):
                ent["url"] = str(part["href"])
            if part.get("language"):
                ent["language"] = str(part["language"])
            entities.append(ent)
        offset_units += units

    return "".join(buf), entities


def extract_all_urls_from_desktop(
    text_field: object,
    text_entities: list[dict] | None = None,
    *,
    extra_urls: Iterable[str] = (),
) -> list[str]:
    text, entities = _desktop_parts_to_text_entities(text_field, text_entities)
    return _collect_entity_urls(text, entities, extra_urls=extra_urls)


def desktop_text_to_markdown(
    text_field: object,
    text_entities: list[dict] | None = None,
    *,
    extra_urls: Iterable[str] = (),
    skip_quote: bool = False,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
    atoll_base_url: str | None = None,
) -> tuple[str, str | None, list[str]]:
    """Convert Telegram Desktop export ``text`` / ``text_entities`` into Markdown."""
    text, entities = _desktop_parts_to_text_entities(text_field, text_entities)
    if not text and not extra_urls:
        return "", None, []
    return entities_to_markdown(
        text,
        entities,
        extra_urls=extra_urls,
        skip_quote=skip_quote,
        own_domains=own_domains,
        channel_username=channel_username,
        atoll_base_url=atoll_base_url,
    )


def _is_ignorable_web_link(text: str, href: str) -> bool:
    if not text or not href:
        return False
    low_href = href.lower()
    if text.startswith("#") and ("t.me/" in low_href or "telegram.me/" in low_href) and "?q=" in low_href:
        return True
    if text.startswith("@"):
        handle = text[1:].strip().lower()
        parsed = urlparse(href)
        host = (parsed.hostname or "").lower()
        path = parsed.path.strip("/").lower()
        if handle and host in {"t.me", "telegram.me"} and path == handle:
            return True
    if _is_atoll_domain_mention_link(text, href):
        return True
    return low_href in {f"mailto:{text.lower()}", f"tel:{text.lower()}"}


def _node_to_markdown(node: object, url_candidates: list[str]) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    name = node.name.lower()
    if name == "br":
        return "\n"
    if name == "tg-emoji":
        return node.get_text()
    if name == "pre":
        code = node.find("code")
        lang = ""
        if code and code.get("class"):
            for cls in code.get("class", []):
                if cls.startswith("language-"):
                    lang = cls.removeprefix("language-")
                    break
        inner = (code or node).get_text()
        fence = _code_fence(inner)
        return f"{fence}{lang}\n{inner}\n{fence}"

    inner = "".join(_node_to_markdown(child, url_candidates) for child in node.children)

    if name in {"b", "strong"}:
        return _wrap_inline(inner, "**")
    if name in {"i", "em"}:
        return _wrap_inline(inner, "*")
    if name in {"s", "del", "strike"}:
        return _wrap_inline(inner, "~~")
    if name == "code":
        if not inner:
            return ""
        delim, pad = _inline_code_delim(inner)
        return f"{delim}{pad}{inner}{pad}{delim}"
    if name == "blockquote":
        lines = inner.strip("\n").splitlines()
        return "\n" + "\n".join(f"> {line}" for line in lines) + "\n"
    if name == "a":
        href = str(node.get("href") or "").strip()
        text = inner.strip()
        if not href:
            return text
        if _is_ignorable_web_link(text, href):
            lead = inner[: len(inner) - len(inner.lstrip())]
            trail = inner[len(inner.rstrip()) :]
            return f"{lead}{text}{trail}"
        url_candidates.append(href)
        if not text or text == href:
            return href
        lead = inner[: len(inner) - len(inner.lstrip())]
        trail = inner[len(inner.rstrip()) :]
        return f"{lead}[{text}]({href}){trail}"
    if name == "span" and "tg-spoiler" in (node.get("class") or []):
        return _wrap_inline(inner, "||")
    return inner


def extract_all_urls_from_web_html(
    tag: Tag | str | None,
    *,
    extra_urls: Iterable[str] = (),
) -> list[str]:
    url_candidates = [str(u).strip() for u in extra_urls if str(u).strip()]
    if tag is None:
        return url_candidates
    root: Tag = BeautifulSoup(tag, "html.parser") if isinstance(tag, str) else tag
    md = "".join(_node_to_markdown(child, url_candidates) for child in root.children)
    url_candidates.extend(_URL_RE.findall(md))
    return url_candidates


def web_html_to_markdown(
    tag: Tag | str | None,
    *,
    extra_urls: Iterable[str] = (),
    skip_quote: bool = False,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
    atoll_base_url: str | None = None,
) -> tuple[str, str | None, list[str]]:
    """Convert a Telegram web widget message text HTML element to Markdown."""
    # Explicit preview URLs take precedence over links embedded in body HTML.
    url_candidates = [str(u).strip() for u in extra_urls if str(u).strip()]
    if tag is None:
        md = ""
    else:
        root: Tag = BeautifulSoup(tag, "html.parser") if isinstance(tag, str) else tag
        md = "".join(_node_to_markdown(child, url_candidates) for child in root.children)
        md = re.sub(r"\n{3,}", "\n\n", md).strip()
        url_candidates.extend(_URL_RE.findall(md))

    hashtags = extract_hashtags(md)
    quote_url = (
        None
        if skip_quote
        else extract_quote_url(
            url_candidates,
            own_domains=own_domains,
            channel_username=channel_username,
            atoll_base_url=atoll_base_url,
        )
    )
    return md, quote_url, hashtags


_FALLBACK_NOTE_RE = re.compile(
    r"\[(?:View original post|View full video|View image|Listen to audio|Attachment(?:\s*\([^)]*\))?|Media attachment)\]\(https?://[^)]+\)"
)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(https?://[^)]+\)")
_FENCE_OPEN_RE = re.compile(r"```[A-Za-z0-9_+\-.]*\s*", re.MULTILINE)


def normalize_for_reconcile(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()[:120]


def normalize_plain_for_reconcile(text: str) -> str:
    cleaned = _FALLBACK_NOTE_RE.sub(" ", text)
    cleaned = _FENCE_OPEN_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("```", " ")
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = re.sub(r"(?m)^>\s*", "", cleaned)
    cleaned = re.sub(r"(\*\*|~~|\|\||[`*])", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()[:120]


def content_hash(
    markdown: str,
    quote_url: str | None,
    reply_url: str | None,
    media_fingerprints: list[str],
) -> str:
    payload = "\n---\n".join(
        [
            markdown.strip(),
            quote_url or "",
            reply_url or "",
            *media_fingerprints,
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
