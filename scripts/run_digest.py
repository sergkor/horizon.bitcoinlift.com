"""Run the crypto digest on this computer, on a schedule.

Each run writes a briefing, commits and pushes it (GitHub Pages then publishes
it), waits until the page is live, and posts it to Telegram. API keys stay in
the local .env file.

Usage: .venv/bin/python -m scripts.run_digest [--once] [--hours N]
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, time as clock, timedelta, timezone
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import time

from dotenv import load_dotenv
import httpx

from scripts import publish_telegram as telegram

ROOT = Path(__file__).resolve().parents[1]
SCHEDULE_UTC = (clock(5, 47), clock(11, 47), clock(17, 47), clock(23, 47))
BRANCH = "main"
BRIEFING_DIRS = ("data/summaries", "docs/_posts")
REQUIRED = ("ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")

POLL_SECONDS = 30
GENERATE_TIMEOUT = 45 * 60
GIT_TIMEOUT = 5 * 60
LIVE_TIMEOUT = 15 * 60


class RunError(Exception):
    """A failure to report without a traceback."""


def log(message: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}", flush=True)


def git(*args: str) -> str:
    # Never wait for a password or passphrase: nobody may be there to type it.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    result = subprocess.run(
        ["git", *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=GIT_TIMEOUT
    )
    if result.returncode:
        raise RunError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


def sync() -> None:
    """Bring the branch up to date and push commits an earlier run could not."""
    branch = git("branch", "--show-current")
    if branch != BRANCH:
        raise RunError(f"Switch to {BRANCH} first; the current branch is {branch or 'detached'}")
    git("fetch", "origin", BRANCH)
    if int(git("rev-list", "--count", f"HEAD..origin/{BRANCH}")):
        try:
            git("rebase", "--autostash", f"origin/{BRANCH}")
        except RunError:
            subprocess.run(["git", "rebase", "--abort"], cwd=ROOT, capture_output=True)
            raise
    if int(git("rev-list", "--count", f"origin/{BRANCH}..HEAD")):
        git("push", "origin", BRANCH)


def commit(message: str, *paths: str) -> bool:
    """Commit changes under ``paths`` only, leaving other local edits alone."""
    paths = tuple(path for path in paths if (ROOT / path).exists())
    if not paths:
        return False
    git("add", "--", *paths)
    changed = git("diff", "--cached", "--name-only", "--", *paths).splitlines()
    if changed:
        git("commit", "-m", message, "--", *changed)
    return bool(changed)


def generate(hours: int | None) -> None:
    command = [sys.executable, "-m", "scripts.crypto_digest"]
    if hours:
        command += ["--hours", str(hours)]
    env = dict(os.environ)
    if env.get("GITHUB_TOKEN") == "ghp_xxx":
        env["GITHUB_TOKEN"] = ""  # the .env.example placeholder makes GitHub refuse every request
    try:
        subprocess.run(command, cwd=ROOT, env=env, check=True, timeout=GENERATE_TIMEOUT)
    except subprocess.CalledProcessError as exc:
        raise RunError(f"The briefing could not be generated (exit code {exc.returncode})") from None
    except subprocess.TimeoutExpired:
        raise RunError("Generating the briefing took too long") from None


def pending_briefing() -> str | None:
    """Slug of the newest briefing if Telegram has not received all of it."""
    names = [path.name for path in telegram.SUMMARIES.glob("horizon-*.md")]
    newest = max(filter(telegram.BRIEFING_NAME.fullmatch, names), default="")
    if newest <= telegram.load_state().get("last_published", ""):
        return None
    return telegram.BRIEFING_NAME.fullmatch(newest)[1]


def wait_until_live(url: str) -> None:
    deadline = time.monotonic() + LIVE_TIMEOUT
    while True:
        try:
            # The changing query avoids a cached "not found" page.
            response = httpx.get(url, params={"t": int(time.time())}, follow_redirects=True, timeout=30)
            if response.status_code == 200:
                return
            problem = f"HTTP {response.status_code}"
        except httpx.HTTPError as exc:
            problem = type(exc).__name__
        if time.monotonic() >= deadline:
            raise RunError(f"{url} is not live ({problem}). Check the Deploy Pages workflow on GitHub")
        time.sleep(POLL_SECONDS)


def deliver() -> None:
    """Push, then post the newest briefing to Telegram once its page is live."""
    sync()
    slug = pending_briefing()
    if not slug:
        return
    url = f"{telegram.site_url()}/briefings/{slug}/"
    log(f"Waiting for {url}")
    wait_until_live(url)
    try:
        telegram.publish()
    finally:
        # Also after a failure: some messages may already be in the channel.
        if commit("Record Telegram publication", telegram.STATE.relative_to(ROOT).as_posix()):
            sync()


@contextmanager
def single_run():
    with open(ROOT / ".git" / "crypto-digest.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunError("Another digest run is in progress") from None
        yield


def run_once(hours: int | None = None) -> None:
    with single_run():
        # Finish what an earlier run could not, before paying for a new briefing.
        deliver()
        log("Generating the briefing")
        generate(hours)
        if commit(f"Crypto digest: {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}", *BRIEFING_DIRS):
            deliver()
        else:
            log("No new stories")


def latest_slot(now: datetime) -> datetime:
    """The most recent scheduled time at or before ``now`` (UTC)."""
    days = (now.date() - timedelta(days=1), now.date())
    slots = [datetime.combine(day, slot, timezone.utc) for day in days for slot in SCHEDULE_UTC]
    return max(slot for slot in slots if slot <= now)


def next_slot(now: datetime) -> datetime:
    days = (now.date(), now.date() + timedelta(days=1))
    slots = [datetime.combine(day, slot, timezone.utc) for day in days for slot in SCHEDULE_UTC]
    return min(slot for slot in slots if slot > now)


def run_forever(hours: int | None = None) -> None:
    handled = latest_slot(datetime.now(timezone.utc))
    log(f"Scheduler started; next run at {next_slot(handled).astimezone():%a %H:%M}")
    while True:
        # Short sleeps, so a run missed while the computer slept starts soon after it wakes.
        time.sleep(POLL_SECONDS)
        slot = latest_slot(datetime.now(timezone.utc))
        if slot <= handled:
            continue
        handled = slot
        try:
            run_once(hours)
            log("Run finished")
        except Exception as exc:  # one failed run must not stop the schedule
            log(f"Run failed: {exc or type(exc).__name__}")
        log(f"Next run at {next_slot(datetime.now(timezone.utc)).astimezone():%a %H:%M}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--once", action="store_true", help="run now and exit, instead of on the schedule")
    parser.add_argument("--hours", type=int, help="collection window; default: since the previous briefing")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    missing = [name for name in REQUIRED if not os.environ.get(name, "").strip()]
    if missing:
        sys.exit(f"Error: set {', '.join(missing)} in {ROOT / '.env'}")
    try:
        if args.once:
            run_once(args.hours)
        else:
            run_forever(args.hours)
    except KeyboardInterrupt:
        sys.exit("Stopped")
    except (RunError, telegram.PublishError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
