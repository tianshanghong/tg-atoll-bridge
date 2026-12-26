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


def test_format_blockquote_handles_multiline_and_blank_lines() -> None:
    from tg_atoll_bridge.formatting import format_blockquote

    assert format_blockquote("  line 1\n\nline 2  ") == "> line 1\n>\n> line 2"
    assert format_blockquote("   ") == ""


def test_quote_url_skips_tme_s_channel_query_and_web_mentions() -> None:
    from tg_atoll_bridge.formatting import extract_all_urls_from_web_html

    html = (
        '<a href="https://t.me/s/my_channel?q=%23tag">#tag</a> '
        '<a href="https://t.me/alice">@alice</a> '
        '<a href="mailto:hi@example.org">hi@example.org</a> '
        '<a href="tel:+15551234">+15551234</a> '
        "<b>bold </b><i> italic</i><s> strike </s>"
        '<span class="tg-spoiler"> secret </span>'
    )
    tag = BeautifulSoup(html, "html.parser")
    md, quote, tags = web_html_to_markdown(tag, channel_username="my_channel")
    assert quote is None
    assert "#tag" in tags
    assert "@alice" in md and "t.me/alice" not in md
    assert "hi@example.org" in md and "mailto:" not in md
    assert "+15551234" in md and "tel:" not in md
    assert md == "#tag @alice hi@example.org +15551234 **bold**  *italic* ~~strike~~  ||secret||"
    assert "https://t.me/s/my_channel?q=%23tag" not in extract_all_urls_from_web_html(tag)


def test_text_link_whitespace_and_backtick_escaping() -> None:
    text = "go label end and `x` plus ```\ncode\n```"
    off_l, len_l = _utf16_offset_len(text, " label ")
    off_c, len_c = _utf16_offset_len(text, "`x`")
    off_p, len_p = _utf16_offset_len(text, "```\ncode\n```")
    md, quote, _ = entities_to_markdown(
        text,
        [
            {"type": "text_link", "offset": off_l, "length": len_l, "url": "https://example.org/l"},
            {"type": "code", "offset": off_c, "length": len_c},
            {"type": "pre", "offset": off_p, "length": len_p, "language": "md"},
        ],
    )
    assert "go [label](https://example.org/l) end" in md
    assert "`` `x` ``" in md
    assert "````md\n```\ncode\n```\n````" in md
    assert quote == "https://example.org/l"

    html = '<pre><code class="language-md">```\ncode\n```</code></pre>'
    web_md, _, _ = web_html_to_markdown(BeautifulSoup(html, "html.parser"))
    assert "````md\n```\ncode\n```\n````" in web_md


def test_extract_channel_post_links_and_boundary_safe_rewrite() -> None:
    from tg_atoll_bridge.formatting import (
        extract_all_urls_from_entities,
        extract_channel_post_links,
        rewrite_markdown_urls,
    )

    urls = [
        "https://t.me/my_channel/12",
        "https://t.me/s/MY_CHANNEL/123?single",
        "https://telegram.me/my_channel/12",
        "https://t.me/s/my_channel?q=%23tag",
        "https://notes.example.com/posts/45",
        "https://notes.example.com/46",
        "https://other.example.com/posts/99",
    ]
    links = extract_channel_post_links(
        urls,
        channel_username="my_channel",
        mirror_base_url="https://notes.example.com",
    )
    assert links == [
        ("https://t.me/my_channel/12", 12),
        ("https://t.me/s/MY_CHANNEL/123?single", 123),
        ("https://telegram.me/my_channel/12", 12),
        ("https://notes.example.com/posts/45", 45),
        ("https://notes.example.com/46", 46),
    ]

    md = "See https://t.me/my_channel/12 and [p123](https://t.me/my_channel/123)."
    rewritten = rewrite_markdown_urls(
        md,
        {
            "https://t.me/my_channel/12": "https://atoll.example.com/p/12",
            "https://t.me/my_channel/123": "https://atoll.example.com/p/123",
        },
    )
    assert rewritten == "See https://atoll.example.com/p/12 and [p123](https://atoll.example.com/p/123)."

    all_urls = extract_all_urls_from_entities(
        "Check ref and https://plain.example/p",
        [{"type": "text_link", "offset": 6, "length": 3, "url": "https://t.me/my_channel/12"}],
        extra_urls=["https://preview.example/x"],
    )
    assert "https://t.me/my_channel/12" in all_urls
    assert "https://plain.example/p" in all_urls
    assert "https://preview.example/x" in all_urls


def test_atoll_domain_mention_links_unwrap_across_all_parsers() -> None:
    parts = [
        ("Thanks ", None),
        ("@alice.example", "https://alice.example/"),
        (" and ", None),
        ("@bob.example", "https://bob.example"),
        (" plus ", None),
        ("@alice.example", "https://alice.example/posts/123"),
        (", ", None),
        ("Alice", "https://alice.example/"),
        (", ", None),
        ("@alice.example", "https://other.example/"),
        (" and ", None),
        ("repo", "https://github.com/example/repo"),
    ]
    full_text = "".join(t for t, _ in parts)
    entities: list[dict] = []
    desktop_parts: list[dict] = []
    html_parts: list[str] = []
    cursor = 0
    for chunk, href in parts:
        units = len(chunk.encode("utf-16-le")) // 2
        if href:
            entities.append({"type": "text_link", "offset": cursor, "length": units, "url": href})
            desktop_parts.append({"type": "text_link", "text": chunk, "href": href})
            html_parts.append(f'<a href="{href}">{chunk}</a>')
        else:
            desktop_parts.append({"type": "plain", "text": chunk})
            html_parts.append(chunk)
        cursor += units

    expected_md = (
        "Thanks @alice.example and @bob.example "
        "plus [@alice.example](https://alice.example/posts/123), "
        "[Alice](https://alice.example/), "
        "[@alice.example](https://other.example/) "
        "and [repo](https://github.com/example/repo)"
    )

    for label, result in [
        ("entities", entities_to_markdown(full_text, entities)),
        ("desktop", desktop_text_to_markdown(None, desktop_parts)),
        ("web", web_html_to_markdown(BeautifulSoup("".join(html_parts), "html.parser"))),
    ]:
        md, quote, _ = result
        assert md == expected_md, f"{label} markdown mismatch: {md!r}"
        assert quote == "https://alice.example/posts/123", f"{label} quote mismatch: {quote!r}"

    # When only @domain home links precede an external link, quote_url must pick the external link.
    solo_text = "cc @alice.example check repo"
    off_m, len_m = _utf16_offset_len(solo_text, "@alice.example")
    off_r, len_r = _utf16_offset_len(solo_text, "repo")
    solo_entities = [
        {"type": "text_link", "offset": off_m, "length": len_m, "url": "https://alice.example/"},
        {"type": "text_link", "offset": off_r, "length": len_r, "url": "https://github.com/example/repo"},
    ]
    solo_desktop = [
        {"type": "plain", "text": "cc "},
        {"type": "text_link", "text": "@alice.example", "href": "https://alice.example/"},
        {"type": "plain", "text": " check "},
        {"type": "text_link", "text": "repo", "href": "https://github.com/example/repo"},
    ]
    solo_html = (
        'cc <a href="https://alice.example/">@alice.example</a> '
        'check <a href="https://github.com/example/repo">repo</a>'
    )
    for label, result in [
        ("entities-solo", entities_to_markdown(solo_text, solo_entities)),
        ("desktop-solo", desktop_text_to_markdown(None, solo_desktop)),
        ("web-solo", web_html_to_markdown(BeautifulSoup(solo_html, "html.parser"))),
    ]:
        md, quote, _ = result
        assert md == "cc @alice.example check [repo](https://github.com/example/repo)", label
        assert quote == "https://github.com/example/repo", label

    # Whitespace inside a web HTML @domain anchor must be preserved when unwrapped.
    ws_html = 'cc<a href="https://alice.example/"> @alice.example </a>done'
    ws_md, ws_quote, _ = web_html_to_markdown(BeautifulSoup(ws_html, "html.parser"))
    assert ws_md == "cc @alice.example done"
    assert ws_quote is None


def test_extra_urls_prioritized_and_own_atoll_post_quote_allowed() -> None:
    from tg_atoll_bridge.formatting import (
        extract_all_urls_from_entities,
        extract_all_urls_from_web_html,
    )

    body = "First https://first.example then https://second.example"
    extra = ["https://chosen.example/article"]
    desktop = [{"type": "plain", "text": body}]
    html = BeautifulSoup(
        'First <a href="https://first.example">one</a> then <a href="https://second.example">two</a>',
        "html.parser",
    )

    assert extract_all_urls_from_entities(body, [], extra_urls=extra)[0] == extra[0]
    assert extract_all_urls_from_web_html(html, extra_urls=extra)[0] == extra[0]
    for label, res in [
        ("entities", entities_to_markdown(body, [], extra_urls=extra)),
        ("desktop", desktop_text_to_markdown(None, desktop, extra_urls=extra)),
        ("web", web_html_to_markdown(html, extra_urls=extra)),
    ]:
        assert res[1] == extra[0], label

    own_domains = {"atoll.example.com", "notes.example.com"}
    atoll_base = "https://atoll.example.com"

    for allowed_url in (
        "https://atoll.example.com/posts/abc_123",
        "https://atoll.example.com/posts/abc_123/",
    ):
        for label, res in [
            (
                "entities",
                entities_to_markdown(
                    f"See {allowed_url}",
                    [],
                    own_domains=own_domains,
                    atoll_base_url=atoll_base,
                ),
            ),
            (
                "desktop",
                desktop_text_to_markdown(
                    f"See {allowed_url}",
                    None,
                    own_domains=own_domains,
                    atoll_base_url=atoll_base,
                ),
            ),
            (
                "web",
                web_html_to_markdown(
                    BeautifulSoup(f'See <a href="{allowed_url}">post</a>', "html.parser"),
                    own_domains=own_domains,
                    atoll_base_url=atoll_base,
                ),
            ),
        ]:
            assert res[1] == allowed_url, (label, allowed_url)

    for rejected_url in (
        "https://atoll.example.com/",
        "https://atoll.example.com/groups/foo",
        "https://atoll.example.com/collections/bar",
        "https://atoll.example.com/posts/abc_123/extra",
        "https://notes.example.com/posts/999",
    ):
        for label, res in [
            (
                "entities",
                entities_to_markdown(
                    f"See {rejected_url}",
                    [],
                    own_domains=own_domains,
                    atoll_base_url=atoll_base,
                ),
            ),
            (
                "desktop",
                desktop_text_to_markdown(
                    f"See {rejected_url}",
                    None,
                    own_domains=own_domains,
                    atoll_base_url=atoll_base,
                ),
            ),
            (
                "web",
                web_html_to_markdown(
                    BeautifulSoup(f'See <a href="{rejected_url}">x</a>', "html.parser"),
                    own_domains=own_domains,
                    atoll_base_url=atoll_base,
                ),
            ),
        ]:
            assert res[1] is None, (label, rejected_url, res[1])


