from tg_atoll_bridge.backfill_web import parse_web_page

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
