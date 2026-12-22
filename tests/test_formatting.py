from bs4 import BeautifulSoup

from tg_atoll_bridge.formatting import (
    desktop_text_to_markdown,
    entities_to_markdown,
    should_skip_post,
    web_html_to_markdown,
)


def _utf16_offset_len(full: str, target: str) -> tuple[int, int]:
    prefix = full.split(target, 1)[0]
    return len(prefix.encode("utf-16-le")) // 2, len(target.encode("utf-16-le")) // 2


def test_utf16_cjk_and_emoji_offsets() -> None:
    text = "你好 🚀 粗体链接 和 #Note"
    off_bold, len_bold = _utf16_offset_len(text, "粗体")
    off_link, len_link = _utf16_offset_len(text, "链接")
    md, quote, tags = entities_to_markdown(
        text,
        [
            {"type": "bold", "offset": off_bold, "length": len_bold},
            {
                "type": "text_link",
                "offset": off_link,
                "length": len_link,
                "url": "https://external.example/post",
            },
        ],
        own_domains={"atoll.example.com"},
        channel_username="my_channel",
    )
    assert md == "你好 🚀 **粗体**[链接](https://external.example/post) 和 #Note"
    assert quote == "https://external.example/post"
    assert "#note" in tags


def test_nested_bold_link_and_code_blocks() -> None:
    text = "Read docs and run print(1)"
    off_docs, len_docs = _utf16_offset_len(text, "docs")
    off_code, len_code = _utf16_offset_len(text, "print(1)")
    md, _, _ = entities_to_markdown(
        text,
        [
            {"type": "bold", "offset": off_docs, "length": len_docs},
            {"type": "text_link", "offset": off_docs, "length": len_docs, "url": "https://docs.example"},
            {"type": "pre", "offset": off_code, "length": len_code, "language": "python"},
        ],
    )
    assert "[**docs**](https://docs.example)" in md
    assert "```python\nprint(1)\n```" in md


def test_quote_url_skips_own_domains_and_channel() -> None:
    text = "Self https://atoll.example.com/p/1 and https://t.me/my_channel/12 then https://blog.example/a."
    _, quote, _ = entities_to_markdown(
        text,
        [],
        own_domains={"atoll.example.com", "notes.example.com"},
        channel_username="my_channel",
    )
    assert quote == "https://blog.example/a"


def test_skip_hashtag_matching() -> None:
    assert should_skip_post(["#notes", "#NoSync"], ("#nosync", "#tgonly")) is True
    assert should_skip_post(["#public"], ("#nosync", "#tgonly")) is False


def test_desktop_text_entities_to_markdown() -> None:
    entities = [
        {"type": "plain", "text": "Hello "},
        {"type": "bold", "text": "世界"},
        {"type": "plain", "text": " "},
        {"type": "text_link", "text": "site", "href": "https://example.org/x"},
        {"type": "plain", "text": "\n"},
        {"type": "pre", "text": "echo hi", "language": "bash"},
    ]
    md, quote, _ = desktop_text_to_markdown(None, entities)
    assert "**世界**" in md
    assert "[site](https://example.org/x)" in md
    assert "```bash\necho hi\n```" in md
    assert quote == "https://example.org/x"


def test_web_html_to_markdown() -> None:
    html = (
        '<b>Title</b><br/>Line with <a href="https://example.org/a">link</a> '
        'and <a href="https://t.me/my_channel?q=%23tag">#tag</a>'
        "<blockquote>Quoted<br/>two</blockquote>"
    )
    tag = BeautifulSoup(html, "html.parser")
    md, quote, tags = web_html_to_markdown(tag, channel_username="my_channel")
    assert "**Title**" in md
    assert "[link](https://example.org/a)" in md
    assert "#tag" in md and "t.me/my_channel?q=" not in md
    assert "> Quoted\n> two" in md
    assert quote == "https://example.org/a"
    assert "#tag" in tags


def test_emphasis_whitespace_peels_outside_commonmark_delimiters() -> None:
    text = "bold trailing world"
    off_b, len_b = _utf16_offset_len(text, "bold ")
    off_i, len_i = _utf16_offset_len(text, " world")
    md, _, _ = entities_to_markdown(
        text,
        [
            {"type": "bold", "offset": off_b, "length": len_b},
            {"type": "italic", "offset": off_i, "length": len_i},
        ],
    )
    assert md == "**bold** trailing *world*"

    strike_text = "A  old  B"
    off_s, len_s = _utf16_offset_len(strike_text, " old ")
    md_s, _, _ = entities_to_markdown(
        strike_text,
        [{"type": "strikethrough", "offset": off_s, "length": len_s}],
    )
    assert md_s == "A  ~~old~~  B"


def test_mid_text_blockquote_and_expandable_blockquote_separate_lines() -> None:
    for btype in ("blockquote", "expandable_blockquote"):
        text = "Intro: line one\nline two After"
        off_q, len_q = _utf16_offset_len(text, "line one\nline two")
        md, _, _ = entities_to_markdown(
            text,
            [{"type": btype, "offset": off_q, "length": len_q}],
        )
        assert md == "Intro: \n> line one\n> line two\nAfter" or md == "Intro:\n> line one\n> line two\nAfter"


def test_nested_italic_inside_text_link_after_emoji() -> None:
    text = "🚀 Read awesome guide now"
    off_link, len_link = _utf16_offset_len(text, "awesome guide")
    off_it, len_it = _utf16_offset_len(text, "awesome")
    md, quote, _ = entities_to_markdown(
        text,
        [
            {
                "type": "text_link",
                "offset": off_link,
                "length": len_link,
                "url": "https://guide.example/docs",
            },
            {"type": "italic", "offset": off_it, "length": len_it},
        ],
    )
    assert md == "🚀 Read [*awesome* guide](https://guide.example/docs) now"
    assert quote == "https://guide.example/docs"

