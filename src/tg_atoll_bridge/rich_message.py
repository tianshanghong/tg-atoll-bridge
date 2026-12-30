from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any

from tg_atoll_bridge.formatting import (
    _URL_RE,
    _code_fence,
    _inline_code_delim,
    _is_atoll_domain_mention_link,
    _wrap_inline,
    extract_hashtags,
    extract_quote_url,
    format_blockquote,
)
from tg_atoll_bridge.models import CanonicalMedia

_MEDIA_BLOCK_FIELDS = {
    "photo": "photo",
    "video": "video",
    "animation": "animation",
    "audio": "audio",
    "voice_note": "voice",
    "document": "document",
}
_ORDERED_LIST_TYPES = {"1", "a", "A", "i", "I"}


def _add_hashtag(raw: str, hashtags: list[str]) -> None:
    tag = raw.strip().lower()
    if not tag:
        return
    if not tag.startswith("#"):
        tag = "#" + tag
    if tag not in hashtags:
        hashtags.append(tag)


def render_rich_text(
    node: object,
    *,
    url_candidates: list[str],
    hashtags: list[str],
) -> str:
    """Render a Telegram Bot API ``RichText`` node into Markdown."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(
            render_rich_text(item, url_candidates=url_candidates, hashtags=hashtags)
            for item in node
        )
    if not isinstance(node, dict):
        return ""

    rtype = str(node.get("type") or "")
    if rtype == "custom_emoji":
        return str(node.get("alternative_text") or node.get("text") or "")
    if rtype == "mathematical_expression":
        expr = str(node.get("expression") or "").strip()
        return f"${expr}$" if expr else ""
    if rtype == "anchor":
        return ""
    if rtype == "button":
        btn = node.get("button")
        if isinstance(btn, dict):
            return str(btn.get("text") or "")
        return str(node.get("text") or "")

    inner = render_rich_text(node.get("text"), url_candidates=url_candidates, hashtags=hashtags)
    if rtype == "bold":
        return _wrap_inline(inner, "**")
    if rtype == "italic":
        return _wrap_inline(inner, "*")
    if rtype == "strikethrough":
        return _wrap_inline(inner, "~~")
    if rtype == "spoiler":
        return _wrap_inline(inner, "||")
    if rtype == "code":
        if not inner:
            return ""
        delim, pad = _inline_code_delim(inner)
        return f"{delim}{pad}{inner}{pad}{delim}"
    if rtype == "url":
        href = str(node.get("url") or "").strip()
        if not href:
            return inner
        stripped = inner.strip()
        if _is_atoll_domain_mention_link(stripped, href):
            return inner
        url_candidates.append(href)
        if not stripped or stripped == href:
            return href
        lead = inner[: len(inner) - len(inner.lstrip())]
        trail = inner[len(inner.rstrip()) :]
        return f"{lead}[{stripped}]({href}){trail}"
    if rtype == "hashtag":
        raw_tag = str(node.get("hashtag") or inner)
        _add_hashtag(raw_tag, hashtags)
        return inner
    # underline, marked, date_time, text_mention, subscript, superscript, mention,
    # email_address, phone_number, bank_card_number, ton_address, cashtag,
    # bot_command, anchor_link, reference, reference_link, and unknown future types.
    return inner


def _render_caption(
    caption: object,
    *,
    url_candidates: list[str],
    hashtags: list[str],
) -> str:
    if not caption:
        return ""
    if isinstance(caption, dict) and ("text" in caption or "credit" in caption) and "type" not in caption:
        text_md = render_rich_text(
            caption.get("text"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
        credit_md = render_rich_text(
            caption.get("credit"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
        if text_md and credit_md:
            return f"{text_md} — {credit_md}"
        return text_md or credit_md
    return render_rich_text(caption, url_candidates=url_candidates, hashtags=hashtags).strip()


def _format_list_marker(item: dict[str, Any], index: int) -> str:
    if item.get("has_checkbox"):
        return "- [x] " if item.get("is_checked") else "- [ ] "
    if str(item.get("type") or "") in _ORDERED_LIST_TYPES:
        raw_val = item.get("value")
        if raw_val is not None:
            return f"{raw_val}. "
        label = str(item.get("label") or "").strip()
        return f"{label} " if label else f"{index}. "
    return "- "


def _escape_table_cell(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().replace("|", "\\|")


def _render_table(
    block: dict[str, Any],
    *,
    url_candidates: list[str],
    hashtags: list[str],
) -> str:
    raw_rows = block.get("cells") or []
    rows: list[list[str]] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, list):
            continue
        cells: list[str] = []
        for cell in raw_row:
            if not isinstance(cell, dict):
                cells.append("")
                continue
            cell_md = render_rich_text(
                cell.get("text"), url_candidates=url_candidates, hashtags=hashtags
            )
            cells.append(_escape_table_cell(cell_md))
        if cells:
            rows.append(cells)

    parts: list[str] = []
    if rows:
        width = max(len(r) for r in rows)
        norm = [r + [""] * (width - len(r)) for r in rows]
        lines = [
            "| " + " | ".join(norm[0]) + " |",
            "| " + " | ".join(["---"] * width) + " |",
        ]
        for row in norm[1:]:
            lines.append("| " + " | ".join(row) + " |")
        parts.append("\n".join(lines))

    caption_md = _render_caption(
        block.get("caption"), url_candidates=url_candidates, hashtags=hashtags
    )
    if caption_md:
        parts.append(caption_md)
    return "\n\n".join(parts)


def render_rich_blocks(
    blocks: list[Any],
    *,
    msg_id: int,
    url_candidates: list[str],
    hashtags: list[str],
    media_out: list[CanonicalMedia],
    location_formatter: Callable[..., str],
    media_extractor: Callable[[dict[str, Any]], list[CanonicalMedia]],
) -> str:
    """Render a list of Telegram Bot API ``RichBlock`` objects into Markdown."""
    sections: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        rendered = _render_single_block(
            block,
            msg_id=msg_id,
            url_candidates=url_candidates,
            hashtags=hashtags,
            media_out=media_out,
            location_formatter=location_formatter,
            media_extractor=media_extractor,
        )
        if rendered:
            sections.append(rendered)
    return "\n\n".join(sections).strip()


def _render_single_block(
    block: dict[str, Any],
    *,
    msg_id: int,
    url_candidates: list[str],
    hashtags: list[str],
    media_out: list[CanonicalMedia],
    location_formatter: Callable[..., str],
    media_extractor: Callable[[dict[str, Any]], list[CanonicalMedia]],
) -> str:
    btype = str(block.get("type") or "")
    if btype in {"anchor", "buttons", "thinking"}:
        return ""
    if btype == "divider":
        return "---"
    if btype in {"paragraph", "footer"}:
        return render_rich_text(
            block.get("text"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
    if btype == "heading":
        text_md = render_rich_text(
            block.get("text"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
        if not text_md:
            return ""
        size = int(block.get("size") or 2)
        level = min(6, max(1, size))
        return f"{'#' * level} {text_md}"
    if btype == "pre":
        code_text = render_rich_text(
            block.get("text"), url_candidates=url_candidates, hashtags=hashtags
        )
        lang = str(block.get("language") or "").strip()
        fence = _code_fence(code_text)
        return f"{fence}{lang}\n{code_text}\n{fence}"
    if btype == "mathematical_expression":
        expr = str(block.get("expression") or "").strip()
        return f"$$\n{expr}\n$$" if expr else ""
    if btype == "list":
        item_lines: list[str] = []
        for idx, item in enumerate(block.get("items") or [], start=1):
            if not isinstance(item, dict):
                continue
            marker = _format_list_marker(item, idx)
            child_blocks = item.get("blocks") or []
            if not child_blocks:
                continue
            child_parts = [
                _render_single_block(
                    cb,
                    msg_id=msg_id,
                    url_candidates=url_candidates,
                    hashtags=hashtags,
                    media_out=media_out,
                    location_formatter=location_formatter,
                    media_extractor=media_extractor,
                )
                for cb in child_blocks
                if isinstance(cb, dict)
            ]
            child_parts = [p for p in child_parts if p]
            if not child_parts:
                continue
            first_lines = child_parts[0].splitlines()
            rendered_item = marker + first_lines[0]
            cont_lines = first_lines[1:]
            for part in child_parts[1:]:
                cont_lines.extend(part.splitlines())
            if cont_lines:
                rendered_item += "\n" + "\n".join(
                    f"  {line}" if line else "" for line in cont_lines
                )
            item_lines.append(rendered_item)
        return "\n".join(item_lines)
    if btype in {"blockquote", "expandable_blockquote"}:
        inner = render_rich_blocks(
            block.get("blocks") or [],
            msg_id=msg_id,
            url_candidates=url_candidates,
            hashtags=hashtags,
            media_out=media_out,
            location_formatter=location_formatter,
            media_extractor=media_extractor,
        )
        credit_md = render_rich_text(
            block.get("credit"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
        if credit_md:
            inner = f"{inner}\n— {credit_md}" if inner else f"— {credit_md}"
        return format_blockquote(inner)
    if btype == "pullquote":
        text_md = render_rich_text(
            block.get("text"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
        credit_md = render_rich_text(
            block.get("credit"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
        if credit_md:
            text_md = f"{text_md}\n— {credit_md}" if text_md else f"— {credit_md}"
        return format_blockquote(text_md)
    if btype == "table":
        return _render_table(block, url_candidates=url_candidates, hashtags=hashtags)
    if btype == "details":
        summary_md = render_rich_text(
            block.get("summary"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
        inner = render_rich_blocks(
            block.get("blocks") or [],
            msg_id=msg_id,
            url_candidates=url_candidates,
            hashtags=hashtags,
            media_out=media_out,
            location_formatter=location_formatter,
            media_extractor=media_extractor,
        )
        parts: list[str] = []
        if summary_md:
            parts.append(f"**{summary_md}**")
        if inner:
            parts.append(inner)
        return "\n\n".join(parts)
    if btype == "map":
        loc = block.get("location") or {}
        lat, lon = loc.get("latitude"), loc.get("longitude")
        if lat is None or lon is None:
            return ""
        cap_md = _render_caption(
            block.get("caption"), url_candidates=url_candidates, hashtags=hashtags
        )
        return location_formatter(lat, lon, title=cap_md or None)
    if btype in {"collage", "slideshow"}:
        parts = []
        inner = render_rich_blocks(
            block.get("blocks") or [],
            msg_id=msg_id,
            url_candidates=url_candidates,
            hashtags=hashtags,
            media_out=media_out,
            location_formatter=location_formatter,
            media_extractor=media_extractor,
        )
        if inner:
            parts.append(inner)
        cap_md = _render_caption(
            block.get("caption"), url_candidates=url_candidates, hashtags=hashtags
        )
        if cap_md:
            parts.append(cap_md)
        return "\n\n".join(parts)
    if btype in _MEDIA_BLOCK_FIELDS:
        target_key = _MEDIA_BLOCK_FIELDS[btype]
        raw_media = block.get(btype)
        cap_md = _render_caption(
            block.get("caption"), url_candidates=url_candidates, hashtags=hashtags
        )
        if raw_media is not None:
            extracted = media_extractor({"message_id": msg_id, target_key: raw_media})
            for item in extracted:
                if cap_md and not item.alt:
                    item.alt = cap_md
                media_out.append(item)
        return cap_md
    # Unknown future block type: preserve any text or nested blocks if present.
    if block.get("blocks"):
        return render_rich_blocks(
            block["blocks"],
            msg_id=msg_id,
            url_candidates=url_candidates,
            hashtags=hashtags,
            media_out=media_out,
            location_formatter=location_formatter,
            media_extractor=media_extractor,
        )
    if block.get("text") is not None:
        return render_rich_text(
            block.get("text"), url_candidates=url_candidates, hashtags=hashtags
        ).strip()
    return ""


def rich_message_to_markdown(
    rich_message: dict[str, Any],
    *,
    msg_id: int,
    extra_urls: Iterable[str] = (),
    skip_quote: bool = False,
    own_domains: set[str] | None = None,
    channel_username: str | None = None,
    atoll_base_url: str | None = None,
    location_formatter: Callable[..., str],
    media_extractor: Callable[[dict[str, Any]], list[CanonicalMedia]],
) -> tuple[str, str | None, list[str], list[str], list[CanonicalMedia]]:
    """Convert a Telegram Bot API ``RichMessage`` into Markdown + refs + media."""
    url_candidates = [str(u).strip() for u in extra_urls if str(u).strip()]
    hashtags: list[str] = []
    media_out: list[CanonicalMedia] = []

    blocks = rich_message.get("blocks") or []
    md = render_rich_blocks(
        blocks,
        msg_id=msg_id,
        url_candidates=url_candidates,
        hashtags=hashtags,
        media_out=media_out,
        location_formatter=location_formatter,
        media_extractor=media_extractor,
    )
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    url_candidates.extend(_URL_RE.findall(md))
    for tag in extract_hashtags(md):
        if tag not in hashtags:
            hashtags.append(tag)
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
    return md, quote_url, hashtags, url_candidates, media_out
