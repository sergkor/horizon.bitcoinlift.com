import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from scripts import crypto_digest as cd, drafts
from scripts.publish_telegram import parse_briefing
from src.models import (
    ClassificationResult, Config, ContentAnalysis, ContentArtifact, ContentBlock, ContentItem, ProcessingResult,
)
from src.scrapers.collector import FetchReport, SourceFetchOutcome
from src.storage.manager import StorageManager

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 26, 12, 5, tzinfo=timezone.utc)


def item(number, *, tags=("markets",), score=8.0, source="rss", title=None, **metadata):
    return ContentItem(
        id=f"{source}:x:{number}", source_type=source, title=title or f"Story {number}",
        url=f"https://example.com/{number}", published_at=NOW - timedelta(minutes=number),
        profile="crypto-news", metadata={"feed_name": "Feed", **metadata},
        processing=ProcessingResult(
            classification=ClassificationResult(profile="crypto-news", method="source_override"),
            analysis=ContentAnalysis(score=score, reason="r", summary="s", tags=list(tags)),
            artifacts={"en": ContentArtifact(language="en", title=title or f"Story {number}", blocks=[
                ContentBlock(id="summary", title="Summary", content="A & B happened.", primary=True)])},
        ),
    )


class FakeAI:
    def __init__(self, response):
        self.response = response
        self.prompts = []

    async def complete(self, system, user, **kwargs):
        self.prompts.append(user)
        return self.response


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "profiles").symlink_to(ROOT / "profiles")
    config = Config.model_validate(json.loads((ROOT / "data/config.json").read_text()))
    return cd.CryptoOrchestrator(config, StorageManager(), now=NOW)


def publish(service, items):
    """Save a draft and approve it unchanged."""
    saved = asyncio.run(service.publisher.publish(items, total_fetched=50, date="ignored"))
    for draft in drafts.load_all(Path("data/drafts")):
        cd.publish_draft(draft, service.config, service.storage, NOW)
    return saved


def test_briefing_is_grouped_by_topic_and_readable_by_the_telegram_step(service):
    items = [item(1, category="security"), item(2, category="markets"), item(3, category=None)]
    publish(service, items)

    briefing = parse_briefing(Path("data/summaries/horizon-2026-12-26-1205-en.md").read_text())
    assert briefing.title == "Crypto Digest - December 26, 2026, 12:05 UTC"
    assert [(s.section, s.title, s.summary) for s in briefing.items] == [
        ("Markets", "Story 2", "A & B happened."),
        ("Security", "Story 1", "A & B happened."),
        ("Other", "Story 3", "A & B happened."),
    ]
    post = Path("docs/_posts/2026-12-26-1205-summary-en.md").read_text()
    assert "date: 2026-12-26 12:05:00 +0000\n" in post
    assert "permalink: /news/2026-12-26-1205/\n" in post
    assert post.count("{% raw %}") == 1 and "Story 1" in post
    assert 'title: "Crypto Digest: December 26, 2026, 12:05 UTC"\n' in post
    stories = next(line for line in post.splitlines() if line.startswith("stories: "))
    assert json.loads(stories.removeprefix("stories: "))[0] == {
        "title": "Story 2", "summary": "A & B happened.",
        "published": "December 26, 2026, 12:03 UTC", "anchor": "item-markets-1",
    }


def test_no_stories_publishes_nothing(service):
    assert publish(service, []) == []
    assert not list(Path("data/summaries").iterdir())
    assert not Path("docs").exists()


def test_tag_sets_category():
    categories = {"security", "markets"}
    assert cd.topic_category(item(1, tags=("#Security", "markets")), categories) == "security"
    assert cd.topic_category(item(1, tags=("wallets", "markets")), categories) == "markets"
    assert cd.topic_category(item(1, tags=("wallets",)), categories) is None


def test_topic_limits_apply(service):
    service.stories = []
    service.__dict__["ai_client"] = FakeAI('{"duplicates": []}')
    items = [item(n, category="markets") for n in range(6)] + [item(9, category="defi")]
    result = asyncio.run(service.select_digest_items(items))
    assert [i.metadata["category"] for i in result.items].count("markets") == 3
    assert [i.metadata["category"] for i in result.items].count("defi") == 1


@pytest.mark.parametrize(("title", "expected"), [
    ("Bitcoin Core 32 released", True),
    ("Show HN: a stablecoin tracker", True),
    ("A new cryptography library", False),
    ("Encrypting your disk", False),
])
def test_hacker_news_keyword_filter(title, expected):
    assert cd.is_crypto_story(item(1, source="hackernews", title=title)) is expected


def test_google_news_is_capped_per_query():
    google = [item(n, category="google-news", feed_name=f"q{n % 2}") for n in range(10)]
    kept = cd.limit_google_news([item(99), *google], limit=2)
    assert [i.id for i in kept] == ["rss:x:99", "rss:x:0", "rss:x:1", "rss:x:2", "rss:x:3"]


def test_collection_skips_published_urls_and_unrelated_hacker_news(service, monkeypatch):
    publish(service, [item(1, category="markets")])
    later = cd.CryptoOrchestrator(service.config, service.storage, now=NOW + timedelta(hours=6))
    windows = []

    def fake_fetch(items):
        async def fetch(since):
            windows.append(since)
            return FetchReport([SourceFetchOutcome("X", "success", items)])
        return fetch

    news = [item(1), item(2), item(3, source="hackernews", title="Rust 2.0"),
            item(4, source="hackernews", title="Ethereum fork")]
    monkeypatch.setattr(later.collector, "fetch", fake_fetch(news))
    monkeypatch.setattr(later.primary_collector, "fetch", fake_fetch([item(5)]))
    since = NOW
    report, items = asyncio.run(later.collect_for_digest(since))

    assert report.total_fetched == 5
    assert sorted(i.title for i in items) == ["Ethereum fork", "Story 2", "Story 5"]
    assert windows == [since, later.now - timedelta(hours=48)]


def test_stories_covered_by_an_earlier_briefing_are_dropped(service):
    publish(service, [item(1, category="markets")])
    later = cd.CryptoOrchestrator(service.config, service.storage, now=NOW + timedelta(hours=6))
    later.__dict__["ai_client"] = ai = FakeAI('{"repeats": [0]}')
    kept = asyncio.run(later.drop_repeats([item(2), item(3)]))
    assert [i.id for i in kept] == ["rss:x:3"]
    assert "Story 1" in ai.prompts[0] and "Story 2" in ai.prompts[0]


def test_unreadable_repeat_answer_keeps_everything(service):
    publish(service, [item(1, category="markets")])
    later = cd.CryptoOrchestrator(service.config, service.storage, now=NOW + timedelta(hours=6))
    later.__dict__["ai_client"] = FakeAI("sorry")
    assert len(asyncio.run(later.drop_repeats([item(2), item(3)]))) == 2


@pytest.mark.parametrize(("hours_ago", "window"), [(None, 24), (3, 8), (10, 12), (90, 24)])
def test_window_reaches_back_to_the_previous_briefing(tmp_path, hours_ago, window):
    if hours_ago is not None:
        name = (NOW - timedelta(hours=hours_ago)).strftime("horizon-%Y-%m-%d-%H%M-en.md")
        (tmp_path / name).touch()
    assert cd.default_window(tmp_path, [], NOW) == window


def draft_of(*items, time=NOW):
    return drafts.Draft(id=time.strftime(drafts.ID_FORMAT), total_fetched=9, items=list(items))


def test_run_only_saves_a_draft(service):
    asyncio.run(service.publisher.publish([item(1)], total_fetched=50, date="ignored"))
    assert not Path("docs/_posts").exists() and not list(Path("data/summaries").iterdir())
    assert drafts.load_all(Path("data/drafts"))[0].id == "2026-12-26-1205"


def test_corrections_and_discards_reach_the_published_files(service):
    draft = draft_of(item(1, category="markets"), item(2, category="markets"))
    draft.edit(0, "title", "Fixed [title]")
    draft.edit(0, "summary", "New *text* & more.")
    draft.edit(0, "background", "Earlier event.")
    draft.discarded = [1]
    cd.publish_draft(draft, service.config, service.storage, NOW + timedelta(hours=3))

    text = Path("data/summaries/horizon-2026-12-26-1505-en.md").read_text()
    assert [(s.title, s.summary) for s in parse_briefing(text).items] == [("Fixed [title]", "New *text* & more.")]
    post = Path("docs/_posts/2026-12-26-1505-summary-en.md").read_text()
    assert "Earlier event." in post and "Story 2" not in post
    assert draft.status == "published"
    draft.edit(0, "background", "")
    assert draft.text(0, "background") == ""


def test_older_draft_approved_later_still_gets_the_newest_address(service):
    first, second = draft_of(item(1)), draft_of(item(2), time=NOW - timedelta(hours=6))
    cd.publish_draft(first, service.config, service.storage, NOW)
    cd.publish_draft(second, service.config, service.storage, NOW)
    assert (first.slug, second.slug) == ("2026-12-26-1205", "2026-12-26-1206")
    cd.publish_draft(second, service.config, service.storage, NOW + timedelta(hours=1))
    assert second.slug == "2026-12-26-1206"  # a repeat overwrites the same files


def test_drafted_stories_do_not_come_back_and_set_the_window(tmp_path):
    old = draft_of(item(1), time=NOW - timedelta(days=9))
    recent = draft_of(item(2), item(3), time=NOW - timedelta(hours=10))
    recent.discarded, recent.status = [0], "discarded"
    stories = cd.earlier_stories(tmp_path, [old, recent], NOW)
    assert [story.url for story in stories] == ["https://example.com/2", "https://example.com/3"]
    assert cd.default_window(tmp_path, [old, recent], NOW) == 12


def test_only_finished_drafts_are_removed(tmp_path):
    waiting, done = (draft_of(item(1), time=NOW - timedelta(days=days)) for days in (20, 21))
    done.status = "discarded"
    drafts.save(tmp_path, waiting)
    drafts.save(tmp_path, done)
    drafts.remove_old(tmp_path, NOW)
    assert drafts.load_all(tmp_path) == [waiting]


def test_sources_are_split_into_short_and_long_windows(service):
    def names(collector):
        return {feed.name for feed in collector.config.sources.rss}

    assert "CoinDesk" in names(service.collector)
    assert "Bitcoin Optech" in names(service.primary_collector)
    assert not names(service.collector) & names(service.primary_collector)
    assert set(service.primary_collector.config.sources.enabled_target_counts()) == {"rss"}


@pytest.mark.parametrize(("answer", "titles"), [('{"stale": [0]}', ["Story 2"]), ("?", ["Story 1", "Story 2"])])
def test_old_stories_are_dropped_after_enrichment(service, monkeypatch, answer, titles):
    async def enriched(self, items):
        return None

    monkeypatch.setattr(cd.HorizonOrchestrator, "enrich_items", enriched)
    service.__dict__["ai_client"] = ai = FakeAI(answer)
    items = [item(1, category="markets"), item(2, category="markets")]
    asyncio.run(service.enrich_items(items))
    publish(service, items)

    text = next(Path("data/summaries").iterdir()).read_text()
    assert [story.title for story in parse_briefing(text).items] == titles
    assert "Today is 2026-12-26" in ai.prompts[0] and "A & B happened." in ai.prompts[0]
