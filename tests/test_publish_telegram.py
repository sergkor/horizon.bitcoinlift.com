import html
from html.parser import HTMLParser
import json

import httpx
import pytest

from scripts import publish_telegram as tg

NAME = "horizon-2026-12-26-1205-en.md"
URL = "https://example.com/briefings/2026-12-26-1205/"
MARKDOWN = r"""# Crypto Digest - 2026-12-26 12:05 UTC

> From 90 items, 2 important content pieces were selected

---

**Ethereum &amp; L2**
1. [Geth 1.0 \<beta\>](#item-ethereum-l2-1) ⭐️ 8.0/10

---

## Ethereum &amp; L2

<a id="item-ethereum-l2-1"></a>
### [Geth 1.0 \[beta\] &lt;fast&gt; &amp; safe](https://example.com/a?x=1&amp;y=2) ⭐️ 8.0/10

Fees fell \*10%\* &amp; blocks &lt; 2s.

rss · CoinDesk · December 26, 2026, 12:00 UTC · [Discussion](https://example.com/d)

**Background**: Not for Telegram.

**Tags**: `#ethereum-l2`

---

## Security

<a id="item-security-1"></a>
### [Exchange hacked](https://example.com/b) ⭐️ 9.0/10

google\_news · Someone · Dec 26, 12:00

---
"""


class Checker(HTMLParser):
    """Fail on tags Telegram would reject as unbalanced."""

    def __init__(self):
        super().__init__()
        self.stack = []

    def handle_starttag(self, tag, attrs):
        assert tag in {"a", "b", "i"}
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack.pop() == tag


def assert_valid_html(text):
    checker = Checker()
    checker.feed(text)
    checker.close()
    assert not checker.stack


def story(index, summary="Text.", section="Markets"):
    return tg.Story(section, f"Story {index}", f"https://example.com/{index}", summary)


def test_parses_rendered_briefing():
    briefing = tg.parse_briefing(MARKDOWN)

    assert briefing.title == "Crypto Digest - 2026-12-26 12:05 UTC"
    assert briefing.items == [
        tg.Story("Ethereum & L2", "Geth 1.0 [beta] <fast> & safe",
                 "https://example.com/a?x=1&y=2", "Fees fell *10%* & blocks < 2s.",
                 "December 26, 2026, 12:00 UTC", "item-ethereum-l2-1"),
        tg.Story("Security", "Exchange hacked", "https://example.com/b", "", anchor="item-security-1"),
    ]


def test_unrecognized_item_heading_is_an_error():
    with pytest.raises(tg.PublishError, match="Unrecognized item heading"):
        tg.parse_briefing("# Title\n\n### No link here\n")


def test_escapes_html_once():
    text = tg.build_messages(tg.parse_briefing(MARKDOWN), URL)[0]

    assert "<b>ETHEREUM &amp; L2</b>" in text
    assert 'href="https://example.com/a?x=1&amp;y=2"' in text
    assert "Geth 1.0 [beta] &lt;fast&gt; &amp; safe" in text
    assert "&amp;amp;" not in text and "&amp;lt;" not in text
    assert_valid_html(text)


def test_attribute_and_script_injection_is_escaped():
    text = tg.render_story(
        tg.Story("X", "<script>", 'https://example.com/"><b>', "</a><i>hi</i>"), with_section=True
    )
    assert "<script>" not in text and "<i>" not in text
    assert_valid_html(text)


def test_splits_only_between_items():
    items = [story(i, "word " * 60) for i in range(40)]
    messages = tg.build_messages(tg.Briefing("Title", items), URL)

    assert len(messages) > 1
    assert all(tg.text_length(message) <= 4096 for message in messages)
    for item in items:
        assert sum(tg.render_story(item, with_section=False) in message for message in messages) == 1
    assert messages[-1].endswith(f'<a href="{URL}">Read more</a>')
    assert sum("Read more" in message for message in messages) == 1
    assert sum("<b>MARKETS</b>" in message for message in messages) == 1


@pytest.mark.parametrize("filler", ["a", "&", "<", "😀", "é & "])
def test_oversized_item_is_shortened_without_breaking_markup(filler):
    text = tg.render_story(story(1, filler * 9000), with_section=True)

    assert 3500 < tg.text_length(text) <= 4096
    assert text.endswith("…")
    assert_valid_html(text)
    assert html.escape(html.unescape(text.split("\n")[-1])) == text.split("\n")[-1]


def test_time_ends_the_story_and_survives_shortening():
    text = tg.render_story(tg.Story("X", "T", "https://example.com/", "& " * 5000, "December 26, 2026, 12:00 UTC"),
                           with_section=True)
    assert text.endswith("…\n<i>December 26, 2026, 12:00 UTC</i>")
    assert tg.text_length(text) <= 4096
    assert_valid_html(text)


def test_length_counts_utf16_units():
    assert tg.text_length("a😀") == 3


def test_footer_moves_to_its_own_message_when_it_does_not_fit():
    header = tg.text_length("<b>T</b>\n\n")
    block = tg.text_length(tg.render_story(story(1), with_section=True))
    messages = tg.build_messages(tg.Briefing("T", [story(1)]), URL, limit=header + block)
    assert len(messages) == 2 and messages[1].startswith("<a href=")


@pytest.fixture
def channel(tmp_path, monkeypatch):
    """A briefing on disk and a fake Telegram that records every request."""
    summaries = tmp_path / "summaries"
    summaries.mkdir()
    (summaries / NAME).write_text(MARKDOWN, encoding="utf-8")
    site = tmp_path / "_config.yml"
    site.write_text('baseurl: "/repo" # path\nurl: "https://example.com" # host\n')
    monkeypatch.setattr(tg, "SUMMARIES", summaries)
    monkeypatch.setattr(tg, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(tg, "SITE_CONFIG", site)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:SECRET")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")

    class Channel:
        requests = []
        responses = []
        sleeps = []

        def handle(self, request):
            self.requests.append(json.loads(request.content))
            answer = self.responses.pop(0) if self.responses else httpx.Response(200, json={"ok": True})
            if isinstance(answer, Exception):
                raise answer
            return answer

    fake = Channel()
    fake.requests, fake.responses, fake.sleeps, fake.summaries = [], [], [], summaries
    client = httpx.Client
    monkeypatch.setattr(tg.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(fake.handle)))
    monkeypatch.setattr(tg.time, "sleep", fake.sleeps.append)
    return fake


def many_messages(channel):
    items = "".join(
        f"### [Story {i}](https://example.com/{i}) ⭐️ 8/10\n\n{'word ' * 150}\n\nrss · X\n\n---\n" for i in range(12)
    )
    (channel.summaries / NAME).write_text(f"# Title\n\n## Markets\n\n{items}", encoding="utf-8")


def test_publishes_once(channel):
    tg.publish()
    tg.publish()

    assert len(channel.requests) == 1
    assert channel.requests[0]["chat_id"] == "-100"
    assert channel.requests[0]["parse_mode"] == "HTML"
    assert "https://example.com/repo/news/2026-12-26-1205/" in channel.requests[0]["text"]
    assert json.loads(tg.STATE.read_text()) == {"last_published": NAME}


def test_only_first_message_has_a_preview(channel):
    many_messages(channel)
    tg.publish()
    disabled = [request["link_preview_options"]["is_disabled"] for request in channel.requests]
    assert len(disabled) > 1
    assert disabled == [False] + [True] * (len(disabled) - 1)


def test_waits_for_retry_after(channel):
    channel.responses = [httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 7}})]
    tg.publish()
    assert channel.sleeps == [7]
    assert len(channel.requests) == 2


def test_gives_up_after_repeated_rate_limits(channel):
    channel.responses = [
        httpx.Response(429, json={"ok": False, "description": "Too Many Requests"}) for _ in range(tg.MAX_ATTEMPTS)
    ]
    with pytest.raises(tg.PublishError, match="429"):
        tg.publish()
    assert len(channel.requests) == tg.MAX_ATTEMPTS


def test_failed_run_resumes_after_the_last_sent_message(channel):
    many_messages(channel)
    channel.responses = [
        httpx.Response(200, json={"ok": True}),
        httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"}),
    ]
    with pytest.raises(tg.PublishError, match="chat not found"):
        tg.publish()
    failed = channel.requests.pop()
    tg.publish()

    texts = [request["text"] for request in channel.requests]
    assert texts[1] == failed["text"]
    assert len(texts) == len(set(texts))


def test_errors_exit_nonzero_without_the_token(channel, monkeypatch, capsys):
    request = httpx.Request("POST", "https://api.telegram.org/bot123:SECRET/sendMessage")
    channel.responses = [httpx.ConnectError("bot123:SECRET", request=request)]
    monkeypatch.setattr("sys.argv", ["publish_telegram.py"])
    with pytest.raises(SystemExit) as error:
        tg.main()
    assert error.value.code not in (0, None)
    assert "ConnectError" in str(error.value.code)
    assert "SECRET" not in str(error.value.code) + "".join(capsys.readouterr())


def test_dry_run_needs_no_credentials_and_sends_nothing(channel, monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    monkeypatch.delenv("TELEGRAM_CHAT_ID")
    tg.publish(dry_run=True)
    assert "Read more" in capsys.readouterr().out
    assert channel.requests == []
    assert not tg.STATE.exists()


def test_corrupt_state_does_not_republish(channel):
    tg.STATE.write_text("{")
    with pytest.raises(tg.PublishError, match="Invalid state"):
        tg.publish()
    assert channel.requests == []
