"""Publish the newest briefing to a Telegram channel.

Reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID from the environment. Progress is
kept in data/telegram_state.json, so a re-run never posts a briefing twice and
resumes one that failed between messages.

Usage: uv run python scripts/publish_telegram.py [--dry-run]
"""

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import re
import sys
import time

from dotenv import load_dotenv
import httpx

ROOT = Path(__file__).resolve().parents[1]
SUMMARIES = ROOT / "data" / "summaries"
STATE = ROOT / "data" / "telegram_state.json"
SITE_CONFIG = ROOT / "docs" / "_config.yml"

MESSAGE_LIMIT = 4096
TITLE_LIMIT = 300
MAX_ATTEMPTS = 5
MAX_RETRY_AFTER = 300

BRIEFING_NAME = re.compile(r"horizon-(\d{4}-\d{2}-\d{2}-\d{4})-en\.md")
_SECTION = re.compile(r"## (.+)")
_ITEM = re.compile(r"### \[((?:\\.|[^\\\]])+)\]\((https?://\S+)\)(?: .*)?")
_SOURCE_LINE = re.compile(r"[a-z\\_]+ · ")
_ANCHOR = re.compile(r'<a id="([^"]+)"></a>')
_PUBLISHED = re.compile(r" · ([A-Z][a-z]+ \d{1,2}, \d{4}, \d\d:\d\d UTC)")
_MARKDOWN_ESCAPE = re.compile(r"\\([\\`*_{}\[\]<>()#+!|.-])")


class PublishError(Exception):
    """A failure to report without a traceback. Never include the bot token."""


@dataclass
class Story:
    section: str
    title: str
    url: str
    summary: str
    published: str = ""
    anchor: str = ""


@dataclass
class Briefing:
    title: str
    items: list[Story] = field(default_factory=list)


def briefing_time(name: str) -> datetime:
    slug = BRIEFING_NAME.fullmatch(name)[1]
    return datetime.strptime(slug, "%Y-%m-%d-%H%M").replace(tzinfo=timezone.utc)


def _plain(markdown: str) -> str:
    """Undo the Markdown and HTML escaping of Horizon's renderer."""
    return html.unescape(_MARKDOWN_ESCAPE.sub(r"\1", markdown)).strip()


def parse_briefing(markdown: str) -> Briefing:
    """Read titles, links and main summaries from a rendered briefing."""
    lines = markdown.splitlines()
    briefing = Briefing(title=_plain(lines[0].removeprefix("# ")) if lines else "")
    section = anchor = ""
    story = None  # the item whose summary is being read
    for line in lines[1:]:
        if line.startswith("### "):
            match = _ITEM.fullmatch(line)
            if not match:
                raise PublishError(f"Unrecognized item heading in briefing: {line[:120]}")
            story = Story(section, _plain(match[1]), html.unescape(match[2]), "", anchor=anchor)
            briefing.items.append(story)
        elif match := _SECTION.fullmatch(line):
            section, story = _plain(match[1]), None
        elif match := _ANCHOR.fullmatch(line):
            anchor = match[1]
        elif _SOURCE_LINE.match(line) or line == "---":
            if story and (match := _PUBLISHED.search(line)):
                story.published = match[1]
            story = None  # the summary ends at the source line
        elif story and line.strip():
            story.summary = f"{story.summary} {_plain(line)}".strip()
    return briefing


def text_length(text: str) -> int:
    """Telegram counts UTF-16 code units. Counting the markup too is conservative."""
    return len(text.encode("utf-16-le")) // 2


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(limit - 1, 0)].rstrip() + "…"


def render_story(story: Story, *, with_section: bool, limit: int = MESSAGE_LIMIT) -> str:
    """Render one item as Telegram HTML, shortening the summary if it cannot fit."""
    heading = f"<b>{html.escape(story.section.upper())}</b>\n\n" if with_section and story.section else ""
    title = html.escape(_shorten(story.title, TITLE_LIMIT))
    heading += f'<b><a href="{html.escape(story.url)}">{title}</a></b>'
    ending = f"\n<i>{html.escape(story.published)}</i>" if story.published else ""
    if text_length(heading + ending) > limit:
        raise PublishError(f"Item link is too long for a Telegram message: {story.title[:80]}")
    # Shorten the plain text, never the markup, so tags and entities stay whole.
    size = len(story.summary)
    while size > 1:
        text = f"{heading}\n{html.escape(_shorten(story.summary, size))}{ending}"
        excess = text_length(text) - limit
        if excess <= 0:
            return text
        size = min(size - 1, size - excess // 6)
    return heading + ending


def build_messages(briefing: Briefing, briefing_url: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Pack whole items into as few messages as the limit allows."""
    messages = []
    current = f"<b>{html.escape(briefing.title)}</b>"
    section = None
    for story in briefing.items:
        block = render_story(story, with_section=story.section != section, limit=limit)
        section = story.section
        if text_length(f"{current}\n\n{block}") <= limit:
            current = f"{current}\n\n{block}"
        else:
            messages.append(current)
            current = block
    footer = f'<a href="{html.escape(briefing_url)}">Read more</a>'
    if text_length(f"{current}\n\n{footer}") <= limit:
        return [*messages, f"{current}\n\n{footer}"]
    return [*messages, current, footer]


def site_url() -> str:
    """The Pages address from docs/_config.yml, which Jekyll itself uses."""
    config = SITE_CONFIG.read_text(encoding="utf-8")
    values = dict(re.findall(r'^(url|baseurl):\s*"([^"]*)"', config, re.MULTILINE))
    if not values.get("url"):
        raise PublishError(f"No url in {SITE_CONFIG}")
    return values["url"].rstrip("/") + values.get("baseurl", "").rstrip("/")


def page_url(slug: str) -> str:
    return f"{site_url()}/news/{slug}/"


def newest_briefing() -> Path:
    paths = [path for path in SUMMARIES.glob("horizon-*.md") if BRIEFING_NAME.fullmatch(path.name)]
    if not paths:
        raise PublishError(f"No briefing found in {SUMMARIES}")
    return max(paths, key=lambda path: path.name)  # names sort by time


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        # Guessing here could post everything again.
        raise PublishError(f"Invalid state file: {STATE}") from exc


def save_state(state: dict) -> None:
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temporary.replace(STATE)


def send_message(client: httpx.Client, token: str, chat_id: str, text: str, *, preview: bool) -> None:
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": not preview},
    }
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = client.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload)
        except httpx.HTTPError as exc:
            # The request URL holds the token, so report only the error type. After a
            # timeout the message may have arrived; retrying could post it twice.
            raise PublishError(f"Telegram request failed: {type(exc).__name__}") from None
        try:
            result = response.json()
        except ValueError:
            result = {}
        if response.status_code == 200 and result.get("ok"):
            return
        if response.status_code == 429 and attempt < MAX_ATTEMPTS:
            delay = result.get("parameters", {}).get("retry_after", 5)
            if delay <= MAX_RETRY_AFTER:
                print(f"Rate limited; retrying in {delay}s", file=sys.stderr)
                time.sleep(delay)
                continue
        detail = result.get("description", "no description")
        raise PublishError(f"Telegram returned HTTP {response.status_code}: {detail}")


def publish(dry_run: bool = False) -> None:
    path = newest_briefing()
    slug = BRIEFING_NAME.fullmatch(path.name)[1]
    briefing = parse_briefing(path.read_text(encoding="utf-8"))
    if not briefing.items:
        raise PublishError(f"No items found in {path.name}")
    messages = build_messages(briefing, page_url(slug))

    if dry_run:
        for number, message in enumerate(messages, start=1):
            preview = "on" if number == 1 else "off"
            print(f"===== Message {number}/{len(messages)} ({text_length(message)} chars, preview {preview}) =====")
            print(message + "\n")
        return

    state = load_state()
    if path.name <= state.get("last_published", ""):
        print(f"{path.name} is already published; nothing to send")
        return
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise PublishError("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")

    partial = state.get("partial", {})
    sent = partial.get("sent", 0) if partial.get("briefing") == path.name else 0
    with httpx.Client(timeout=30) as client:
        for index in range(sent, len(messages)):
            send_message(client, token, chat_id, messages[index], preview=index == 0)
            state["partial"] = {"briefing": path.name, "sent": index + 1}
            save_state(state)
    save_state({"last_published": path.name})
    print(f"Published {path.name} in {len(messages)} message(s)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="print the messages instead of sending them")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    try:
        publish(args.dry_run)
    except (PublishError, OSError) as exc:
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
