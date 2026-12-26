import httpx
import respx

from tg_atoll_bridge.backfill_web import fetch_channel_history, parse_web_page

SAMPLE_HTML = """
<html><body>
<div class="tgme_widget_message" data-post="my_channel/10">
  <div class="tgme_widget_message_forwarded_from">
    <span class="tgme_widget_message_forwarded_from_name">Some Channel</span>
  </div>
  <div class="tgme_widget_message_text js-message_text">First <b>note</b> with <a href="https://example.org/doc">doc</a></div>
  <a class="tgme_widget_message_link_preview" href="https://example.org/doc"></a>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-01T08:00:00+00:00"></time>
  </div>
</div>

<div class="tgme_widget_message" data-post="my_channel/11">
  <a class="tgme_widget_message_reply" href="https://t.me/my_channel/10">
    <div class="tgme_widget_message_text">First note with doc</div>
  </a>
  <div class="tgme_widget_message_grouped_wrap">
    <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn.example/p1.jpg')"></a>
    <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn.example/p2.jpg')"></a>
  </div>
  <div class="tgme_widget_message_text js-message_text">Album caption</div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-02T09:00:00+00:00"></time>
  </div>
</div>

<div class="tgme_widget_message" data-post="my_channel/12">
  <div class="message_media_not_supported_wrap">
    <div class="message_media_not_supported">Media is too big</div>
  </div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-03T10:00:00+00:00"></time>
  </div>
</div>

<div class="tgme_widget_message" data-post="other_channel/99">
  <div class="tgme_widget_message_text js-message_text">Should ignore</div>
</div>
</body></html>
"""


def test_parse_web_page_extracts_all_types() -> None:
    posts = parse_web_page(SAMPLE_HTML, "my_channel")
    assert [p.primary_msg_id for p in posts] == [10, 11, 12]

    p10, p11, p12 = posts
    assert p10.forwarded_from == "Some Channel"
    assert "**note**" in p10.markdown
    assert p10.quote_url == "https://example.org/doc"

    assert p11.reply_to_msg_id == 10
    assert len(p11.media) == 2
    assert p11.media[0].remote_url == "https://cdn.example/p1.jpg"
    assert p11.media[1].remote_url == "https://cdn.example/p2.jpg"
    assert p11.markdown == "Album caption"

    assert p12.has_unsupported_media is True
    assert p12.markdown == ""


def test_parse_web_page_extracts_sibling_album_msg_ids() -> None:
    html = """
<html><body>
<div class="tgme_widget_message" data-post="my_channel/11">
  <div class="tgme_widget_message_grouped_wrap">
    <a class="tgme_widget_message_photo_wrap" href="https://t.me/my_channel/11" style="background-image:url('https://cdn.example/p1.jpg')"></a>
    <a class="tgme_widget_message_photo_wrap" href="https://t.me/my_channel/12" style="background-image:url('https://cdn.example/p2.jpg')"></a>
  </div>
  <div class="tgme_widget_message_text js-message_text">Two-photo album</div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-02T09:00:00+00:00"></time>
  </div>
</div>
</body></html>
"""
    posts = parse_web_page(html, "my_channel")
    assert len(posts) == 1
    assert posts[0].primary_msg_id == 11
    assert posts[0].msg_ids == [11, 12]


@respx.mock
async def test_fetch_channel_history_forwards_own_domains() -> None:
    html = """
<html><body>
<div class="tgme_widget_message" data-post="my_channel/1">
  <div class="tgme_widget_message_text js-message_text">Mirror <a href="https://notes.example.com/posts/99">post</a> and <a href="https://atoll.example.com/p/1">self</a></div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-01T00:00:00+00:00"></time>
  </div>
</div>
</body></html>
"""
    respx.get("https://t.me/s/my_channel").mock(return_value=httpx.Response(200, text=html))
    posts = await fetch_channel_history(
        "my_channel",
        own_domains={"notes.example.com", "atoll.example.com"},
        page_delay=0.0,
    )
    assert len(posts) == 1
    assert posts[0].quote_url is None


def test_parse_web_page_internal_links_forward_url_video_thumb_and_poll() -> None:
    html = """
<html><body>
<div class="tgme_widget_message" data-post="my_channel/20">
  <div class="tgme_widget_message_forwarded_from">
    <a class="tgme_widget_message_forwarded_from_name" href="https://t.me/my_channel/5">My Channel</a>
  </div>
  <div class="tgme_widget_message_text js-message_text">
    See <a href="https://t.me/my_channel/6">old</a> and <a href="https://notes.example.com/posts/7">mirror</a>
    and <a href="https://t.me/s/my_channel?q=%23tag">#tag</a> and <a href="https://t.me/bob">@bob</a>
  </div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-05T00:00:00+00:00"></time>
  </div>
</div>

<div class="tgme_widget_message" data-post="my_channel/21">
  <div class="message_media_not_supported_wrap">
    <i class="tgme_widget_message_video_thumb" style="background-image:url('https://cdn.example/vthumb.jpg')"></i>
    <div class="message_media_not_supported">Media is too big</div>
  </div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-06T00:00:00+00:00"></time>
  </div>
</div>

<div class="tgme_widget_message" data-post="my_channel/22">
  <div class="tgme_widget_message_poll">
    <div class="tgme_widget_message_poll_question">Favorite?</div>
    <div class="tgme_widget_message_poll_options">
      <div class="tgme_widget_message_poll_option_text">Cats</div>
      <div class="tgme_widget_message_poll_option_text">Dogs</div>
    </div>
  </div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-07T00:00:00+00:00"></time>
  </div>
</div>
</body></html>
"""
    posts = parse_web_page(
        html,
        "my_channel",
        own_domains={"notes.example.com", "atoll.example.com"},
        mirror_base_url="https://notes.example.com",
    )
    p20, p21, p22 = posts
    assert p20.quote_url is None
    assert p20.forwarded_from_url == "https://t.me/my_channel/5"
    assert p20.forwarded_from_msg_id == 5
    assert p20.internal_quote_links == [
        ("https://t.me/my_channel/6", 6),
        ("https://notes.example.com/posts/7", 7),
    ]

    assert p21.has_unsupported_media is True
    assert len(p21.media) == 1
    assert p21.media[0].kind == "video"
    assert p21.media[0].thumb_remote_url == "https://cdn.example/vthumb.jpg"

    assert p22.markdown == "**Poll:** Favorite?\n\n- Cats\n- Dogs"


def test_parse_web_page_skips_service_messages() -> None:
    html = """
<html><body>
<div class="tgme_widget_message text_not_supported_wrap service_message js-widget_message" data-post="my_channel/5">
  <div class="tgme_widget_message_text js-message_text">Channel name was changed to «Foo»</div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-01T00:00:00+00:00"></time>
  </div>
</div>
<div class="tgme_widget_message text_not_supported_wrap js-widget_message" data-post="my_channel/6">
  <div class="tgme_widget_message_text js-message_text">Real post</div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-01T00:01:00+00:00"></time>
  </div>
</div>
</body></html>
"""
    posts = parse_web_page(html, "my_channel")
    assert [p.primary_msg_id for p in posts] == [6]


@respx.mock
async def test_web_preview_priority_and_own_atoll_post_quote() -> None:
    html = """
<html><body>
<div class="tgme_widget_message" data-post="my_channel/30">
  <div class="tgme_widget_message_text js-message_text">
    First <a href="https://first.example">one</a> then <a href="https://second.example">two</a>
  </div>
  <a class="tgme_widget_message_link_preview" href="https://second.example"></a>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-08T00:00:00+00:00"></time>
  </div>
</div>
<div class="tgme_widget_message" data-post="my_channel/31">
  <div class="tgme_widget_message_text js-message_text">
    Self <a href="https://atoll.example.com/posts/note_9">post</a>
  </div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-08T00:01:00+00:00"></time>
  </div>
</div>
<div class="tgme_widget_message" data-post="my_channel/32">
  <div class="tgme_widget_message_text js-message_text">
    Mirror <a href="https://notes.example.com/posts/99">post</a> and <a href="https://atoll.example.com/">home</a>
  </div>
  <div class="tgme_widget_message_footer">
    <time datetime="2026-01-08T00:02:00+00:00"></time>
  </div>
</div>
</body></html>
"""
    own_domains = {"notes.example.com", "atoll.example.com"}
    atoll_base = "https://atoll.example.com"

    direct = parse_web_page(
        html,
        "my_channel",
        own_domains=own_domains,
        mirror_base_url="https://notes.example.com",
        atoll_base_url=atoll_base,
    )
    assert [p.quote_url for p in direct] == [
        "https://second.example",
        "https://atoll.example.com/posts/note_9",
        None,
    ]

    respx.get("https://t.me/s/my_channel").mock(return_value=httpx.Response(200, text=html))
    fetched = await fetch_channel_history(
        "my_channel",
        own_domains=own_domains,
        mirror_base_url="https://notes.example.com",
        atoll_base_url=atoll_base,
        page_delay=0.0,
    )
    assert [p.quote_url for p in fetched] == [
        "https://second.example",
        "https://atoll.example.com/posts/note_9",
        None,
    ]

