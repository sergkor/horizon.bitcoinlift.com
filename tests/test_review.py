from datetime import datetime, timezone
from html.parser import HTMLParser

import httpx
import pytest

from scripts import drafts, review
from scripts.publish_telegram import PublishError
from src.models import (
    ClassificationResult, ContentAnalysis, ContentArtifact, ContentBlock, ContentItem, ProcessingResult,
)

ME = 42
ID = "2026-12-26-1205"


def item(number):
    return ContentItem(
        id=f"rss:x:{number}", source_type="rss", title="raw", url=f"https://example.com/{number}",
        published_at=datetime(2026, 12, 26, 12, tzinfo=timezone.utc), metadata={"category": "markets"},
        processing=ProcessingResult(
            classification=ClassificationResult(profile="crypto-news", method="source_override"),
            analysis=ContentAnalysis(score=8, reason="r", summary="s", tags=[]),
            artifacts={"en": ContentArtifact(language="en", title=f"Story <{number}>", blocks=[
                ContentBlock(id="summary", title="Summary", content="A & B.", primary=True),
                ContentBlock(id="background", title="Background", content="Before."),
            ])},
        ),
    )


class Api:
    """A fake Telegram: remembers calls and shows the current text of each message."""

    def __init__(self):
        self.calls, self.chat, self.fail = [], {}, None

    def call(self, method, **payload):
        self.calls.append((method, payload))
        if self.fail and self.fail(method, payload):
            raise PublishError("offline")
        if "text" in payload and "chat_id" in payload:
            assert payload["chat_id"] == ME and len(payload["text"]) <= 4096
            HTMLParser().feed(payload["text"])
            number = payload.get("message_id") or 100 + len(self.chat)
            self.chat[number] = payload
            return {"message_id": number}
        return True


@pytest.fixture
def chat(tmp_path):
    api, published = Api(), []

    def publish(draft):
        published.append([draft.text(draft.items.index(kept), "title") for kept in draft.kept])
        draft.status = "published"
        drafts.save(tmp_path, draft)
        return "https://example.com/news/x/"

    drafts.save(tmp_path, drafts.Draft(id=ID, total_fetched=9, items=[item(1), item(2)]))
    reviewer = review.Reviewer(api, ME, tmp_path, publish)
    reviewer.api, reviewer.published = api, published
    reviewer.draft = lambda: drafts.load_all(tmp_path)[0]
    return reviewer


def press(chat, action, index=0, sender=ME):
    chat.handle({"callback_query": {"id": "q", "from": {"id": sender}, "data": f"{action}:{ID}:{index}"}})


def answer(chat, text, question=None, sender=ME, chat_type="private"):
    message = {"from": {"id": sender}, "chat": {"type": chat_type}, "text": text}
    if question:
        message["reply_to_message"] = {"message_id": question}
    chat.handle({"message": message})


def buttons(payload):
    return [b["callback_data"].split(":")[0] for row in payload["reply_markup"]["inline_keyboard"] for b in row]


def test_sends_each_draft_once_and_resumes(chat):
    chat.api.fail = lambda method, payload: "Story &lt;2&gt;" in payload["text"]
    with pytest.raises(PublishError):
        chat.send_new()
    chat.api.fail = None
    assert chat.send_new() == 1 and chat.send_new() == 0
    texts = [payload["text"] for payload in chat.api.chat.values()]
    assert len(texts) == 3 and "Story &lt;1&gt;" in texts[0] and "Before." in texts[0]
    assert "2 of 2 stories" in texts[2]
    assert buttons(chat.api.chat[100]) == ["title", "summary", "background", "discard"]


def test_discard_and_restore_a_story(chat):
    chat.send_new()
    press(chat, "discard", 0)
    press(chat, "discard", 0)
    assert chat.draft().discarded == [0]
    assert "Discarded" in chat.api.chat[100]["text"] and "1 of 2" in chat.api.chat[102]["text"]
    press(chat, "restore", 0)
    assert chat.draft().discarded == [] and "2 of 2" in chat.api.chat[102]["text"]


@pytest.mark.parametrize(("field", "text", "expected"), [
    ("title", "Better\n title", "Better title"),
    ("summary", "New <b> & text", "New <b> & text"),
    ("background", "-", ""),
])
def test_correct_a_story(chat, field, text, expected):
    chat.send_new()
    press(chat, field, 1)
    question = max(chat.api.chat)
    assert chat.api.chat[question]["reply_markup"] == {"force_reply": True}
    answer(chat, text, question)
    assert chat.draft().text(1, field) == expected
    assert chat.draft().text(0, field) == item(1).processing.artifacts["en"].title or field != "title"
    if expected:
        assert review.html.escape(expected, quote=False) in chat.api.chat[101]["text"]
    else:
        assert "Background" not in chat.api.chat[101]["text"]


def test_rejects_empty_and_long_answers(chat):
    chat.send_new()
    press(chat, "title", 0)
    question = max(chat.api.chat)
    answer(chat, "", question)
    answer(chat, "x" * 201, question)
    assert chat.draft().text(0, "title") == "Story <1>"
    answer(chat, "hello")
    assert chat.api.chat[max(chat.api.chat)]["text"] == review.HELP


def test_publishes_only_what_is_left_and_only_once(chat):
    chat.send_new()
    press(chat, "discard", 0)
    press(chat, "publish")
    assert chat.published == [["Story <2>"]]
    assert "Published 1" in chat.api.chat[102]["text"]
    press(chat, "discard", 1)
    press(chat, "discardall")
    assert chat.draft().status == "published" and chat.draft().discarded == [0]


def test_failure_is_reported_with_a_way_to_retry(chat):
    chat.send_new()
    publish = chat.publish

    def fail(draft):
        raise RuntimeError("push <failed>")

    chat.publish = fail
    press(chat, "publish")
    control = chat.api.chat[102]
    assert "push &lt;failed&gt;" in control["text"] and "publish" in buttons(control)
    chat.publish = publish
    press(chat, "publish")
    assert len(chat.published) == 1


def test_discard_all_can_be_undone(chat):
    chat.send_new()
    press(chat, "discardall")
    press(chat, "publish")
    assert chat.draft().status == "discarded" and not chat.published
    assert buttons(chat.api.chat[102]) == ["reopen"]
    press(chat, "reopen")
    assert chat.draft().status == "review"


def test_ignores_everyone_else(chat):
    chat.send_new()
    press(chat, "title", 0)
    question, calls = max(chat.api.chat), len(chat.api.calls)
    press(chat, "publish", sender=7)
    press(chat, "discardall", sender=7)
    answer(chat, "hacked", question, sender=7)
    answer(chat, "hacked", question, chat_type="group")
    assert len(chat.api.calls) == calls and not chat.published
    assert chat.draft().status == "review" and chat.draft().text(0, "title") == "Story <1>"


def test_a_failing_update_is_not_repeated(chat):
    updates = [{"update_id": 5, "callback_query": {"id": "q", "from": {"id": ME}, "data": "broken"}}]
    chat.api.call = lambda method, **payload: updates if method == "getUpdates" else True
    with pytest.raises(ValueError):
        chat.poll()
    assert chat.offset == 6


def test_errors_never_contain_the_token(monkeypatch):
    def handler(request):
        raise httpx.ConnectError(str(request.url), request=request)

    client = httpx.Client
    monkeypatch.setattr(review.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler)))
    with pytest.raises(PublishError) as error:
        review.BotApi("123:SECRET").call("getUpdates")
    assert "SECRET" not in str(error.value) and "ConnectError" in str(error.value)
