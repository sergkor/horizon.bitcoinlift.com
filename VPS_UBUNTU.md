# Run Crypto Digest on an Ubuntu VPS

A VPS keeps the schedule running when your own computer is off. Commands tested on Ubuntu 24.04.

> **Run it in one place only.** Stop the script on your Mac before starting it here (Ctrl+C in its terminal). Two copies would post the same news twice.

## 1. Create a user and install the tools

Log in to the VPS as root (or put `sudo` in front of each command):

```bash
apt update && apt install -y git curl ca-certificates openssh-client
adduser --disabled-password --gecos "" digest
su - digest
```

Run the rest as `digest`, until step 5. Install [uv](https://docs.astral.sh/uv/), which sets up Python and the packages:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.local/bin/env
```

## 2. Let the VPS push to GitHub

Create a key for this server. It has no passphrase, because the script runs unattended:

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519 -C crypto-digest-vps
cat ~/.ssh/id_ed25519.pub
```

In the GitHub repository, open **Settings → Deploy keys → Add deploy key**, paste the printed line, tick **Allow write access**, and save. This key works for this repository only.

Then connect once:

```bash
ssh -T git@github.com
```

Type `yes` only if the fingerprint shown is `SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU`. A greeting that ends in "GitHub does not provide shell access" means it worked.

## 3. Get the code and set up Python

```bash
git clone git@github.com:sergkor/horizon.bitcoinlift.com.git ~/horizon
cd ~/horizon
uv sync --locked --python 3.12
git config user.name "Crypto Digest"
git config user.email "crypto-digest@bitcoinlift.com"
```

uv downloads Python 3.12 if the server does not have it. The packages go into `~/horizon/.venv`. The name and email appear on the public commits, so change them if you like.

## 4. Add the keys

```bash
(umask 077 && nano .env)
```

Add these three lines with your real values, then save (Ctrl+O, Enter, Ctrl+X):

```
ANTHROPIC_API_KEY=...
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=-100...
```

Only the `digest` user and root can read the file, and git ignores it.

Next, tell the script who approves the news. Run this, then send your bot any private message in Telegram:

```bash
.venv/bin/python -m scripts.run_digest --reviewer-id
```

Add the `TELEGRAM_REVIEWER_ID=...` line it prints to `.env`. If the service is already running, stop it first with `systemctl stop crypto-digest`.

Now check everything by starting one draft. It uses Claude credit but publishes nothing:

```bash
.venv/bin/python -m scripts.run_digest --once
```

The stories arrive in your private chat with the bot. The buttons work once the service from step 5 is running.

## 5. Keep it running

Go back to root with `exit`, then create the service:

```bash
cat > /etc/systemd/system/crypto-digest.service <<'EOF'
[Unit]
Description=Crypto Digest scheduler
Wants=network-online.target
After=network-online.target

[Service]
User=digest
WorkingDirectory=/home/digest/horizon
ExecStart=/home/digest/horizon/.venv/bin/python -m scripts.run_digest
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now crypto-digest
```

It now starts at boot and restarts if it stops. It drafts news at 05:47, 11:47, 17:47 and 23:47 UTC (`SCHEDULE_UTC` in `scripts/run_digest.py`), but the log shows the next run in the server's time zone.

## Everyday commands

Run as root:

| Task | Command |
| --- | --- |
| Is it running? | `systemctl status crypto-digest` |
| Follow the log | `journalctl -u crypto-digest -f` |
| Stop it | `systemctl disable --now crypto-digest` |
| Draft now | `su - digest -c 'cd ~/horizon && .venv/bin/python -m scripts.run_digest --once'` |

After you push code or schedule changes from your computer, update the VPS. Avoid doing this while a run is in progress:

```bash
su - digest -c 'cd ~/horizon && git pull --ff-only && ~/.local/bin/uv sync --locked --python 3.12'
systemctl restart crypto-digest
```

On your own computer, run `git pull` before editing, because the VPS pushes new commits all day.

## Common problems

| Log or error | Fix |
| --- | --- |
| `Error: set ANTHROPIC_API_KEY…` | `.env` is missing, incomplete, or not in `/home/digest/horizon`. |
| `Permission denied (publickey)` | The deploy key is not on GitHub, or the clone uses another address. Check `git remote -v`. |
| `The key you are authenticating with has been marked as read only` | Delete the deploy key and add it again with **Allow write access**. |
| `Host key verification failed` | Run `ssh -T git@github.com` as `digest` once (step 2). |
| `Please tell me who you are` | Run the two `git config` commands in step 3. |
| `… is not live` | The site did not deploy. Check **Actions → Deploy Pages** on GitHub. The next run retries the Telegram post. |
| A news source fails only on the VPS | Some sites block data-center addresses. The other sources still work. |
