"""Run the crypto digest on this computer, on a schedule.

Each run writes a draft and sends it to the reviewer in a private Telegram chat.
Once approved there, it is committed and pushed (GitHub Pages then publishes it)
and, when the page is live, posted to the Telegram channel. API keys stay in the
local .env file.

Usage: .venv/bin/python -m scripts.run_digest [--once | --reviewer-id] [--hours N]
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

from scripts import crypto_digest, publish_telegram as telegram
from scripts.drafts import Draft
from scripts.review import BotApi, Reviewer, find_reviewer
from src.storage.manager import StorageManager

ROOT = Path(__file__).resolve().parents[1]
SCHEDULE_UTC = (clock(5, 47), clock(11, 47), clock(17, 47), clock(23, 47))
BRANCH = "main"
BRIEFING_DIRS = ("data/summaries", "docs/_posts")
REQUIRED = ("ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_REVIEWER_ID")

POLL_SECONDS = 30
GENERATE_TIMEOUT = 45 * 60
GIT_TIMEOUT = 5 * 60
LIVE_TIMEOUT = 15 * 60
RETRY_AFTER = timedelta(minutes=10)


class RunError(Exception):
    """A failure to report without a traceback."""


class NotStarted(RunError):
    """A run that failed before paying for a draft, so repeating it is free."""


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
        raise RunError(f"The draft could not be generated (exit code {exc.returncode})") from None
    except subprocess.TimeoutExpired:
        raise RunError("Writing the draft took too long") from None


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
    commit(f"Crypto digest: {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}", *BRIEFING_DIRS)
    sync()
    slug = pending_briefing()
    if not slug:
        return
    url = telegram.page_url(slug)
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


def run_once(reviewer: Reviewer, hours: int | None = None) -> None:
    with single_run():
        # Finish what an earlier run could not, before paying for a new draft.
        try:
            deliver()
        except (RunError, telegram.PublishError, OSError, subprocess.SubprocessError) as exc:
            raise NotStarted(str(exc)) from exc
        log("Writing a draft")
        generate(hours)
        log("Draft sent for review" if reviewer.send_new() else "No new stories")


def publish(draft: Draft) -> str:
    """Publish an approved draft and return its address. Safe to repeat after a failure."""
    with single_run():
        deliver()
        if draft.status == "review":
            storage = StorageManager()
            crypto_digest.publish_draft(draft, storage.load_config(), storage, datetime.now(timezone.utc))
            deliver()
    log(f"Published {draft.slug}")
    return telegram.page_url(draft.slug)


def latest_slot(now: datetime) -> datetime:
    """The most recent scheduled time at or before ``now`` (UTC)."""
    days = (now.date() - timedelta(days=1), now.date())
    slots = [datetime.combine(day, slot, timezone.utc) for day in days for slot in SCHEDULE_UTC]
    return max(slot for slot in slots if slot <= now)


def next_slot(now: datetime) -> datetime:
    days = (now.date(), now.date() + timedelta(days=1))
    slots = [datetime.combine(day, slot, timezone.utc) for day in days for slot in SCHEDULE_UTC]
    return min(slot for slot in slots if slot > now)


def run_forever(reviewer: Reviewer, hours: int | None = None) -> None:
    handled = latest_slot(datetime.now(timezone.utc))
    log(f"Scheduler started; next run at {next_slot(handled).astimezone():%a %H:%M}")
    problem = ""
    retry_at = None
    while True:
        try:
            try:
                with single_run():  # a run with --once sends its draft itself
                    reviewer.send_new()
            except RunError:
                pass
            reviewer.poll()  # waits for button presses and replies
            problem = ""
        except Exception as exc:  # neither the network nor one bad message may stop the schedule
            if str(exc) != problem:
                problem = str(exc)
                log(f"Review chat: {problem or type(exc).__name__}")
            time.sleep(POLL_SECONDS)
        # Checked often, so a run missed while the computer slept starts soon after it wakes.
        now = datetime.now(timezone.utc)
        slot = latest_slot(now)
        if slot <= handled and (retry_at is None or now < retry_at):
            continue
        handled, retry_at = slot, None
        try:
            run_once(reviewer, hours)
        except NotStarted as exc:  # for example, the network was down
            retry_at = datetime.now(timezone.utc) + RETRY_AFTER
            log(f"Run could not start: {exc}")
            log(f"Trying again at {retry_at.astimezone():%a %H:%M}")
            continue
        except Exception as exc:  # one failed run must not stop the schedule
            log(f"Run failed: {exc or type(exc).__name__}")
        log(f"Next run at {next_slot(datetime.now(timezone.utc)).astimezone():%a %H:%M}")


def show_reviewer_id(api: BotApi) -> None:
    print("Send your bot any private message in Telegram now. Waiting 90 seconds…", flush=True)
    people = find_reviewer(api)
    if not people:
        raise RunError("No private message arrived")
    for user_id, name in people:
        print(f"TELEGRAM_REVIEWER_ID={user_id}   # {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="write a draft now, send it for review, and exit")
    mode.add_argument("--reviewer-id", action="store_true", help="show the Telegram ID to put in .env, and exit")
    parser.add_argument("--hours", type=int, help="collection window; default: since the previous draft")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    required = ("TELEGRAM_BOT_TOKEN",) if args.reviewer_id else REQUIRED
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        sys.exit(f"Error: set {', '.join(missing)} in {ROOT / '.env'}")
    os.chdir(ROOT)  # Horizon uses relative paths
    try:
        api = BotApi(os.environ["TELEGRAM_BOT_TOKEN"].strip())
        if args.reviewer_id:
            show_reviewer_id(api)
            return
        try:
            reviewer_id = int(os.environ["TELEGRAM_REVIEWER_ID"])
        except ValueError:
            raise RunError("TELEGRAM_REVIEWER_ID must be a number") from None
        reviewer = Reviewer(api, reviewer_id, telegram.SUMMARIES.parent / "drafts", publish)
        if args.once:
            run_once(reviewer, args.hours)
            log("Your answers are handled only while the scheduler is running on this computer")
        else:
            run_forever(reviewer, args.hours)
    except KeyboardInterrupt:
        sys.exit("Stopped")
    except (RunError, telegram.PublishError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
