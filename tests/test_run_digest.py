from datetime import datetime, timezone
import json
import subprocess

import httpx
import pytest

from scripts import publish_telegram as tg
from scripts import run_digest as rd

SLUG = "2026-12-26-1205"


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A clone with a local remote; generating and posting are recorded, not done."""
    remote, root = tmp_path / "remote.git", tmp_path / "repo"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    sh(tmp_path, "clone", "-q", str(remote), str(root))
    for key, value in {"user.name": "T", "user.email": "t@example.com", "commit.gpgsign": "false"}.items():
        sh(root, "config", key, value)
    sh(root, "checkout", "-q", "-B", "main")
    (root / "notes.txt").write_text("one\n")
    sh(root, "add", ".")
    sh(root, "commit", "-qm", "start")
    sh(root, "push", "-q", "origin", "main")

    monkeypatch.setattr(rd, "ROOT", root)
    monkeypatch.setattr(tg, "SUMMARIES", root / "data/summaries")
    monkeypatch.setattr(tg, "STATE", root / "data/telegram_state.json")
    monkeypatch.setattr(tg, "site_url", lambda: "https://example.com")
    events = []

    def generate(hours):
        events.append("generate")
        for folder, name in (("data/summaries", f"horizon-{SLUG}-en.md"), ("docs/_posts", f"{SLUG}-summary-en.md")):
            (root / folder).mkdir(parents=True, exist_ok=True)
            (root / folder / name).write_text("briefing\n")

    def wait(url):
        assert f"docs/_posts/{SLUG}-summary-en.md" in sh(remote, "ls-tree", "-r", "--name-only", "main")
        events.append(url)

    def publish():
        events.append("telegram")
        tg.STATE.write_text(json.dumps({"last_published": f"horizon-{SLUG}-en.md"}))

    monkeypatch.setattr(rd, "generate", generate)
    monkeypatch.setattr(rd, "wait_until_live", wait)
    monkeypatch.setattr(tg, "publish", publish)
    root_and = type("Repo", (), {"root": root, "remote": remote, "events": events})
    return root_and


def test_run_pushes_then_waits_then_posts(repo):
    (repo.root / "notes.txt").write_text("unfinished\n")
    (repo.root / "staged.txt").write_text("staged\n")
    sh(repo.root, "add", "staged.txt")
    rd.run_once()

    assert repo.events == ["generate", f"https://example.com/briefings/{SLUG}/", "telegram"]
    pushed = sh(repo.remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert "data/telegram_state.json" in pushed
    # The user's own edits are neither committed nor lost.
    assert "staged.txt" not in pushed
    assert sh(repo.remote, "show", "main:notes.txt") == "one"
    assert (repo.root / "notes.txt").read_text() == "unfinished\n"


def test_failed_telegram_post_is_finished_before_a_new_briefing(repo, monkeypatch):
    publish = tg.publish

    def fail():
        raise tg.PublishError("chat not found")

    monkeypatch.setattr(tg, "publish", fail)
    with pytest.raises(tg.PublishError):
        rd.run_once()
    with pytest.raises(tg.PublishError):
        rd.run_once()
    assert repo.events.count("generate") == 1

    monkeypatch.setattr(tg, "publish", publish)
    repo.events.clear()
    rd.run_once()
    assert repo.events[1:] == ["telegram", "generate"]


def test_no_new_stories_sends_nothing(repo, monkeypatch):
    before = sh(repo.remote, "rev-parse", "main")
    monkeypatch.setattr(rd, "generate", lambda hours: None)
    rd.run_once()
    assert repo.events == []
    assert sh(repo.remote, "rev-parse", "main") == before


def test_remote_commits_are_merged_in(repo, tmp_path):
    other = tmp_path / "other"
    sh(tmp_path, "clone", "-q", str(repo.remote), str(other))
    (other / "remote.txt").write_text("x\n")
    sh(other, "add", ".")
    sh(other, "-c", "user.name=O", "-c", "user.email=o@example.com", "-c", "commit.gpgsign=false", "commit", "-qm", "r")
    sh(other, "push", "-q", "origin", "main")
    (repo.root / "notes.txt").write_text("unfinished\n")
    rd.run_once()
    assert (repo.root / "remote.txt").exists()
    assert (repo.root / "notes.txt").read_text() == "unfinished\n"
    assert sh(repo.root, "rev-parse", "HEAD") == sh(repo.remote, "rev-parse", "main")


def test_refuses_other_branches_and_overlapping_runs(repo):
    with rd.single_run(), pytest.raises(rd.RunError, match="in progress"):
        rd.run_once()
    sh(repo.root, "checkout", "-qb", "feature")
    with pytest.raises(rd.RunError, match="Switch to main"):
        rd.run_once()
    assert repo.events == []


def test_wait_until_live(monkeypatch):
    codes = [404, 404, 200]
    monkeypatch.setattr(rd.httpx, "get", lambda *a, **k: httpx.Response(codes.pop(0)))
    monkeypatch.setattr(rd.time, "sleep", lambda seconds: None)
    rd.wait_until_live("https://example.com/")
    assert codes == []
    monkeypatch.setattr(rd, "LIVE_TIMEOUT", 0)
    monkeypatch.setattr(rd.httpx, "get", lambda *a, **k: httpx.Response(404))
    with pytest.raises(rd.RunError, match="HTTP 404"):
        rd.wait_until_live("https://example.com/")


@pytest.mark.parametrize("now, latest, following", [
    ("2026-12-26 05:46", "2026-12-25 23:47", "2026-12-26 05:47"),
    ("2026-12-26 05:47", "2026-12-26 05:47", "2026-12-26 11:47"),
    ("2026-12-26 23:59", "2026-12-26 23:47", "2026-12-27 05:47"),
])
def test_slots(now, latest, following):
    def utc(text):
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)

    assert rd.latest_slot(utc(now)) == utc(latest)
    assert rd.next_slot(utc(now)) == utc(following)


def test_schedule_survives_a_failed_run_and_catches_up_once(monkeypatch):
    times = iter(["11:00", "11:46", "18:30", "18:31", "18:32", "23:48", "23:49"])

    class Clock(datetime):
        current = None

        @classmethod
        def now(cls, tz=None):
            return cls.current if tz else cls.current.replace(tzinfo=None)

    def advance(seconds=0):
        value = next(times, None)
        if value is None:
            raise KeyboardInterrupt
        Clock.current = Clock.strptime(f"2026-12-26 {value}", "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)

    runs = []

    def run(hours):
        runs.append(Clock.current.strftime("%H:%M"))
        raise rd.RunError("offline")

    advance()
    monkeypatch.setattr(rd, "datetime", Clock)
    monkeypatch.setattr(rd.time, "sleep", advance)
    monkeypatch.setattr(rd, "run_once", run)
    with pytest.raises(KeyboardInterrupt):
        rd.run_forever()
    assert runs == ["18:30", "23:48"]
