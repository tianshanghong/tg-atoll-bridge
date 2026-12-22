from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from urllib.parse import urlparse

from bs4 import BeautifulSoup, NavigableString, Tag

_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")
_HASHTAG_RE = re.compile(r"(?<!\w)#[^\s#.,;:!?()\[\]{}\"'<>`*~]+", re.UNICODE)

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

_INLINE_EMPHASIS_TYPES = {"bold", "italic", "strikethrough"}
_BLOCKQUOTE_TYPES = {"blockquote", "expandable_blockquote"}


def _is_external_quote_candidate(
    url: str,
    *,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if own_domains and host in own_domains:
        return False
    if channel_username and host in {"t.me", "telegram.me"}:
        path = parsed.path.lstrip("/")
        if path.lower().startswith(channel_username.lower() + "/") or path.lower() == channel_username.lower():
            return False
    return True


def _clean_url(url: str) -> str:
    return url.rstrip(".,;:!?)")


def extract_quote_url(
    candidates: Iterable[str],
    *,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
) -> str | None:
    for raw in candidates:
        url = _clean_url(raw.strip())
        if _is_external_quote_candidate(
            url, own_domains=own_domains, channel_username=channel_username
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
        return "`"
    if etype == "pre":
        lang = str(entity.get("language") or "").strip()
        return f"```{lang}\n"
    if etype in _BLOCKQUOTE_TYPES:
        return "\n> "
    if etype in _BLOCKQUOTE_TYPES:
        return "\n"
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
        return "`"
    if etype == "pre":
        return "\n```"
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


def entities_to_markdown(
    text: str,
    entities: list[dict] | None = None,
    *,
    skip_quote: bool = False,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
) -> tuple[str, str | None, list[str]]:
    """Convert Telegram text + UTF-16 offset entities into Markdown.

    Returns ``(markdown, quote_url, hashtags)``.
    """
    if not text:
        return "", None, []

    raw = text.encode("utf-16-le")
    total_units = len(raw) // 2

    url_candidates: list[str] = []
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
        elif etype == "text_link":
            href = str(ent.get("url") or ent.get("href") or "").strip()
            if href:
                url_candidates.append(href)
        elif etype == "url":
            url_candidates.append(slice_text.strip())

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
            supported.append(item)

    for tag in extract_hashtags(text):
        if tag not in hashtags:
            hashtags.append(tag)

    for match in _URL_RE.findall(text):
        url_candidates.append(match)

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
            url_candidates, own_domains=own_domains, channel_username=channel_username
        )
    )
    return md, quote_url, hashtags


def desktop_text_to_markdown(
    text_field: object,
    text_entities: list[dict] | None = None,
    *,
    skip_quote: bool = False,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
) -> tuple[str, str | None, list[str]]:
    """Convert Telegram Desktop export ``text`` / ``text_entities`` into Markdown."""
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
        return "", None, []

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

    return entities_to_markdown(
        "".join(buf),
        entities,
        skip_quote=skip_quote,
        own_domains=own_domains,
        channel_username=channel_username,
    )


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
        return f"```{lang}\n{inner}\n```"

    inner = "".join(_node_to_markdown(child, url_candidates) for child in node.children)

    if name in {"b", "strong"}:
        return f"**{inner}**" if inner else ""
    if name in {"i", "em"}:
        return f"*{inner}*" if inner else ""
    if name in {"s", "del", "strike"}:
        return f"~~{inner}~~" if inner else ""
    if name == "code":
        return f"`{inner}`" if inner else ""
    if name == "blockquote":
        lines = inner.strip("\n").splitlines()
        return "\n" + "\n".join(f"> {line}" for line in lines) + "\n"
    if name == "a":
        href = str(node.get("href") or "").strip()
        if href:
            url_candidates.append(href)
        text = inner.strip()
        if not href:
            return text
        if not text or text == href:
            return href
        # Unwrap t.me hashtag/mention links cleanly.
        if text.startswith("#") and "t.me/" in href and "?q=" in href:
            return text
        return f"[{text}]({href})"
    if name == "span" and "tg-spoiler" in (node.get("class") or []):
        return f"||{inner}||" if inner else ""
    return inner


def web_html_to_markdown(
    tag: Tag | str | None,
    *,
    extra_urls: Iterable[str] = (),
    skip_quote: bool = False,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
) -> tuple[str, str | None, list[str]]:
    """Convert a Telegram web widget message text HTML element to Markdown."""
    if tag is None:
        md = ""
        url_candidates: list[str] = list(extra_urls)
    else:
        if isinstance(tag, str):
            soup = BeautifulSoup(tag, "html.parser")
            root: Tag = soup
        else:
            root = tag
        url_candidates = []
        md = "".join(_node_to_markdown(child, url_candidates) for child in root.children)
        md = re.sub(r"\n{3,}", "\n\n", md).strip()
        url_candidates.extend(_URL_RE.findall(md))
        url_candidates.extend(extra_urls)

    hashtags = extract_hashtags(md)
    quote_url = (
        None
        if skip_quote
        else extract_quote_url(
            url_candidates, own_domains=own_domains, channel_username=channel_username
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
