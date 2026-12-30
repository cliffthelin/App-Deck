# Data and privacy

> What the launcher remembers, what ever leaves the computer, and how to publish the code without publishing yourself.

## What is stored

Everything lives in one SQLite file, `launcher.sqlite`, in the data folder (`./data` or `LAUNCHER_DATA_DIR`). Old files from earlier
layouts are moved to `data/legacy/` and never deleted.

| Table | Holds |
|-------|-------|
| `meta`, `settings` | the schema version and your settings (names of key variables, never keys) |
| `process_match` | program names you typed for apps the launcher could not match |
| `icon_overrides` | the icon you chose or uploaded |
| `update_state` | the last read-only update check per app |
| `details_cache`, `details_overrides` | descriptions read from package data or public pages, and homepage links you added |
| `runtime_state`, `launch_events`, `launch_summary` | what was running, when you opened apps, the "frequently opened" list |
| `log_sessions`, `log_entries` | warnings and errors seen in the system log after you started an app |
| `groups`, `app_groups`, `group_aliases` | your groups, which app you moved where, and renamed built-in groups |
| `ai_chats`, `ai_messages` | assistant conversations and the evidence each answer saw |

All of it describes your computer. **None of it belongs in a public repository.**

## What can leave the computer

| What | When | Where it goes |
|------|------|---------------|
| An assistant question and a short list of your apps | only after you allow a model that is not on this computer | that provider |
| A page request for details (a store page, a project page, a README) | only when you press **Look up online** | the public site, read through a restricted fetcher; private addresses are refused |
| Nothing else | | search and Discover only build links; you open them yourself |

Detection and `detect.py` make no network requests. Their report shows `~` for your home folder and prints no host or user name.

## Keep out of version control

```text
data/   *.sqlite   *.sqlite-*   *.db        your state
.env    .env.*     *.pem   *.key            secrets (the launcher itself never needs one)
collab/ HANDOFF*.md                          working notes: they name paths, drives and installed apps
*.log   __pycache__/                         noise
```

## Before you publish: the audit

Run each command inside the repository. Every one should print nothing (or only generic words you recognise).

```bash
# your own names, paths, drive labels and mail addresses (put your own words in the pattern)
git grep -nIiE "your-user-name|your-real-name|@your-mail|/home/[a-z]|/run/media/[A-Za-z]|/mnt/[a-z]|<a-drive-label>"

# secrets, in every commit, not just the latest
git grep -nIE "(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{12,}|BEGIN (RSA|OPENSSH|EC|PRIVATE))" $(git rev-list --all)

# addresses and ids that identify a machine
git grep -nIE "([0-9]{1,3}\.){3}[0-9]{1,3}|([0-9a-f]{2}:){5}[0-9a-f]{2}" | grep -v "127\.0\.0\.1"

# files that were ever tracked and deleted (history keeps them)
git log --all --diff-filter=D --name-only --format= | sort -u
```

Then check what a stranger would see: which apps your tests name, which model names and ports appear, which drive labels are in examples.
Tests must find what they need on the machine (any snap, any flatpak, any mounted drive) instead of naming yours.

### A clean copy

History cannot be edited out of a normal clone safely, so publish a fresh repository made from the files you audited:

```bash
mkdir ../public-copy && git archive HEAD | tar -x -C ../public-copy
cd ../public-copy && git init -q -b main && git add -A && git commit -q -m "Initial public version"
```

Run the audit again inside the copy, run the tests from the copy, and only then add a remote.
