"""Review drafts in a private Telegram chat before anything is published."""

from collections.abc import Callable
import html
from pathlib import Path
import time

import httpx

from scripts import drafts
from scripts.drafts import Draft
from scripts.publish_telegram import PublishError, render_story

POLL_SECONDS = 25
MAX_ATTEMPTS = 3
LIMITS = {"title": 200, "summary": 1200, "background": 1200}
HELP = "I send you drafts to review. Use the buttons under a story, and reply to my question to change its text."


class BotApi:
    def __init__(self, token: str):
        self._url = f"https://api.telegram.org/bot{token}/"
        self._client = httpx.Client(timeout=POLL_SECONDS + 15)

    def call(self, method: str, **payload):
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._client.post(self._url + method, json=payload)
                result = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                # The request URL holds the token, so report only the error type.
                raise PublishError(f"Telegram {method} failed: {type(exc).__name__}") from None
            if result.get("ok"):
                return result["result"]
            if response.status_code == 429 and attempt < MAX_ATTEMPTS:
                time.sleep(min(result.get("parameters", {}).get("retry_after", 5), 60))
                continue
            raise PublishError(f"Telegram {method} failed: {result.get('description', response.status_code)}")


def find_reviewer(api: BotApi, seconds: int = 90) -> list[tuple[int, str]]:
    """IDs and names of people who recently wrote to the bot in private."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        updates = api.call("getUpdates", timeout=10, allowed_updates=["message", "callback_query"])
        people = {
            update["message"]["from"]["id"]: update["message"]["from"].get("first_name", "")
            for update in updates
            if update.get("message", {}).get("chat", {}).get("type") == "private"
        }
        if people:
            return list(people.items())
    return []


class Reviewer:
    def __init__(self, api: BotApi, reviewer_id: int, directory: Path, publish: Callable[[Draft], str]):
        self.api = api
        self.reviewer_id = reviewer_id
        self.directory = directory
        self.publish = publish  # publishes a draft and returns its address; safe to repeat
        self.offset = 0

    # Sending drafts

    def send_new(self) -> int:
        """Send drafts that are not in the chat yet, resuming one that failed halfway."""
        sent = 0
        for draft in drafts.load_all(self.directory):
            if draft.status != "review" or draft.control:
                continue
            for index in range(len(draft.items)):
                if index not in draft.messages:
                    message = self._send(**self._story(draft, index))
                    draft.messages[index] = message["message_id"]
                    drafts.save(self.directory, draft)
            draft.control = self._send(**self._control(draft))["message_id"]
            drafts.save(self.directory, draft)
            sent += 1
        return sent

    def _send(self, text: str, **options) -> dict:
        return self.api.call(
            "sendMessage", chat_id=self.reviewer_id, text=text, parse_mode="HTML",
            link_preview_options={"is_disabled": True}, **options,
        )

    def _update(self, message_id: int | None, content: dict) -> None:
        if message_id is None:
            return
        try:
            self.api.call(
                "editMessageText", chat_id=self.reviewer_id, message_id=message_id, parse_mode="HTML",
                link_preview_options={"is_disabled": True}, **content,
            )
        except PublishError as exc:
            if "not modified" not in str(exc):
                raise

    def _story(self, draft: Draft, index: int) -> dict:
        def button(label: str, action: str) -> dict:
            return {"text": label, "callback_data": f"{action}:{draft.id}:{index}"}

        story = draft.stories()[index]
        if index in draft.discarded:
            return {
                "text": f"🗑 Discarded: <s>{html.escape(story.title)}</s>",
                "reply_markup": {"inline_keyboard": [[button("↩️ Restore", "restore")]]},
            }
        story.section = draft.items[index].metadata.get("category") or "other"
        text = render_story(story, with_section=True, limit=2800)
        if background := draft.text(index, "background"):
            background = background[:LIMITS["background"]]
            text += f"\n\n<b>Background:</b> {html.escape(background, quote=False)}"
        return {
            "text": text,
            "reply_markup": {"inline_keyboard": [
                [button("✏️ Title", "title"), button("✏️ Summary", "summary"), button("✏️ Background", "background")],
                [button("🗑 Discard", "discard")],
            ]},
        }

    def _control(self, draft: Draft, note: str = "") -> dict:
        def button(label: str, action: str) -> dict:
            return {"text": label, "callback_data": f"{action}:{draft.id}:0"}

        kept = len(draft.kept)
        heading = f"<b>Draft from {draft.time:%B} {draft.time.day}, {draft.time:%Y, %H:%M} UTC</b>\n"
        if draft.status == "discarded":
            text, rows = "Discarded. Nothing was published.", [[button("↩️ Restore draft", "reopen")]]
        else:
            text = f"{kept} of {len(draft.items)} stories will be published to the site and the channel."
            rows = [[button(f"✅ Publish {kept}", "publish")]] if kept else []
            rows.append([button("🗑 Discard all", "discardall")])
        if note:
            text = note
        return {"text": heading + text, "reply_markup": {"inline_keyboard": rows}}

    # Handling answers

    def poll(self, timeout: int = POLL_SECONDS) -> None:
        updates = self.api.call(
            "getUpdates", offset=self.offset, timeout=timeout, allowed_updates=["message", "callback_query"]
        )
        for update in updates:
            # Move on first, so one update that fails cannot block the rest.
            self.offset = update["update_id"] + 1
            self.handle(update)

    def handle(self, update: dict) -> None:
        if query := update.get("callback_query"):
            if query["from"]["id"] == self.reviewer_id:
                self._pressed(query)
        elif message := update.get("message"):
            if message.get("from", {}).get("id") == self.reviewer_id and message["chat"]["type"] == "private":
                self._answered(message)

    def _find(self, draft_id: str) -> Draft | None:
        return next((draft for draft in drafts.load_all(self.directory) if draft.id == draft_id), None)

    def _notify(self, query: dict, text: str = "") -> None:
        try:
            self.api.call("answerCallbackQuery", callback_query_id=query["id"], text=text)
        except PublishError:
            pass  # too old to answer; the action itself still counts

    def _pressed(self, query: dict) -> None:
        action, draft_id, number = query["data"].split(":")
        draft, index = self._find(draft_id), int(number)
        if draft is None:
            return self._notify(query, "This draft no longer exists.")
        if action == "publish" and draft.status != "discarded":
            self._notify(query, "Publishing…")
            return self._publish(draft)
        if action == "reopen" and draft.status == "discarded":
            draft.status = "review"
        elif draft.status != "review":
            return self._notify(query, f"This draft is already {draft.status}.")
        elif action == "discardall":
            draft.status = "discarded"
        elif action == "discard" and index not in draft.discarded:
            draft.discarded.append(index)
        elif action == "restore" and index in draft.discarded:
            draft.discarded.remove(index)
        elif action in LIMITS:
            self._notify(query)
            return self._ask(draft, index, action)
        drafts.save(self.directory, draft)
        self._notify(query)
        if action in ("discard", "restore"):
            self._update(draft.messages.get(index), self._story(draft, index))
        self._update(draft.control, self._control(draft))

    def _ask(self, draft: Draft, index: int, field: str) -> None:
        current = draft.text(index, field)
        text = f"Reply with the new {field} for “{html.escape(draft.text(index, 'title'), quote=False)}”."
        if field == "background":
            text += " Send - to remove it."
        if current:
            text += f"\n\nTap to copy the current text:\n<code>{html.escape(current, quote=False)}</code>"
        message = self._send(text, reply_markup={"force_reply": True})
        draft.prompts[message["message_id"]] = (index, field)
        drafts.save(self.directory, draft)

    def _answered(self, message: dict) -> None:
        question = message.get("reply_to_message", {}).get("message_id")
        draft = next((d for d in drafts.load_all(self.directory) if question in d.prompts), None)
        if draft is None:
            self._send(HELP)
            return
        if draft.status != "review":
            self._send(f"This draft is already {draft.status}, so nothing was changed.")
            return
        index, field = draft.prompts[question]
        text = " ".join(message.get("text", "").split())
        if field == "background" and text == "-":
            text = ""
        elif not text:
            self._send("Please reply with text.")
            return
        if len(text) > LIMITS[field]:
            self._send(f"That is {len(text)} characters; the limit is {LIMITS[field]}. Reply again with a shorter text.")
            return
        draft.edit(index, field, text)
        drafts.save(self.directory, draft)
        self._update(draft.messages.get(index), self._story(draft, index))
        self._send(f"✅ {field.capitalize()} updated.")

    def _publish(self, draft: Draft) -> None:
        if not draft.kept:
            return
        self._update(draft.control, {"text": "Publishing… This can take a few minutes."})
        try:
            url = self.publish(draft)
        except Exception as exc:  # the reviewer must learn about any failure
            reason = html.escape(str(exc) or type(exc).__name__, quote=False)[:1000]
            note = f"⚠️ Publishing failed: {reason}\n\nPress Publish to try again."
            self._update(draft.control, self._control(self._find(draft.id) or draft, note))
            return
        self._update(draft.control, {"text": f"✅ Published {len(draft.kept)} stories: {html.escape(url)}"})
