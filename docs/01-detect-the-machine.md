# Detect the machine

> The read-only checks that tell you what a computer has, so a rebuild never has to guess.

Run them any time with `python3 detect.py` (add `--json` for machine-readable output), or press **Check this computer** on the Help
page. Every probe reads one file or runs one harmless command, changes nothing, and gives the same answer for the same machine.
The report shows `~` for your home folder and prints no host or user name, so it is safe to paste into an issue.

## 1. Whole-machine probes

| # | Detect | How (read-only) | A good result | If it is missing |
|---|--------|-----------------|---------------|------------------|
| 1 | Python | `python3 --version` | 3.10 or newer; standard library only | install `python3` |
| 2 | Operating system and desktop | `/etc/os-release`, `$XDG_CURRENT_DESKTOP`, `$XDG_SESSION_TYPE` | a Linux desktop that follows freedesktop standards | the launcher may still work, but groups and icons rely on those standards |
| 3 | App folders | the freedesktop rule: each folder in `$XDG_DATA_DIRS` (default `/usr/local/share:/usr/share`) and `$XDG_DATA_HOME` (default `~/.local/share`), plus the Snap and Flatpak export folders, each with `/applications` added | at least one folder holds `*.desktop` files | set `LAUNCHER_APP_DIRS` to the folders that hold them |
| 4 | Package systems | `dpkg-query -W`, `snap list`, `flatpak list --app` | one or more present | where an app came from stays "unknown"; details show only what its desktop entry says |
| 5 | Services | `systemctl list-unit-files --type=service --state=enabled` | a list of enabled services | the Services section stays empty |
| 6 | System log | `journalctl -n 1 --no-pager -q` | exit code 0 | add the user to the `systemd-journal` (or `adm`) group and log in again; log watching shows nothing until then |
| 7 | Running programs | read the numbered folders under `/proc` | readable | power buttons cannot show what is running |
| 8 | Drives | `/proc/self/mountinfo` | mount points listed; removable ones sit under `/run/media/<user>/<LABEL>` or `/media/<user>/<LABEL>` | group-by-drive and the Missing page cannot place apps |
| 9 | Icon themes | `/usr/share/icons`, `~/.local/share/icons`, `/usr/share/pixmaps` | at least one exists | apps without an icon use an emoji tile |
| 10 | Data folder | create and delete a temporary file there; `sqlite3.sqlite_version`; free space | writable | set `LAUNCHER_DATA_DIR` to a writable folder |
| 11 | Model servers | `GET http://127.0.0.1:<port>/v1/models` on the usual loopback ports (more with `LAUNCHER_EXTRA_MODEL_PORTS=port,port`) | a server lists at least one model | optional; use the Claude subscription instead, or none |
| 12 | Claude command | `which claude` | found | optional |
| 13 | The launcher's port | a connection attempt to `127.0.0.1:$LAUNCHER_PORT` (default 8000) | "in use" while it runs, "free" before | choose another port with `LAUNCHER_PORT` |

Drive **labels** are read from the machine at run time. They are never part of a rule, a group definition or a document.

## 2. Per-app probes (what the launcher works out for every app)

| Detect | Rule, in order | When the rule cannot decide |
|--------|----------------|-----------------------------|
| Which desktop entry wins | a later folder's file with the same name replaces an earlier one (the freedesktop rule) | n/a: always decided |
| Group | an AI-related word or the standard `ArtificialIntelligence` / `MachineLearning` category, else the first category the entry lists | the group is a technical tag or `Other`: see "needs judgment" below |
| What the app runs | the first real program in `Exec`, skipping `env VAR=x`, `sh -c`, `bash -c` and similar wrappers; `TryExec` takes priority | an inline shell script: shown as "inline", never accused of being missing |
| Is it missing, and why | the target is a file: on an unmounted drive means `drive_offline`, on a mounted one means `file_missing`; a command is looked up on `PATH` | n/a: always decided |
| Where it came from | an `Exec` in `/snap/bin/<name>` is a snap; `flatpak run <id>` is a flatpak; `dpkg -S <desktop file>` names a deb package; anything else is `manual` | `manual` is a valid answer: nothing is invented |
| Which processes are its own | the program name, program file or interpreted script, matched whole. Names too generic to be safe (`sleep`, `python3`, `bash`, ...) are never matched | the app is marked **untracked** and you can type a name in Settings |
| Its icon | your override, else the entry's `Icon=` (an absolute path, or a name looked up in the icon themes), else an emoji tile chosen from words in its name and description | the emoji rule has no match: a coloured tile with the app's first letter |

## 3. Reading the result

| Status | Meaning |
|--------|---------|
| ok | the probe found what it needs |
| info | optional or situational (a model server, the Claude command, whether the port is busy) |
| warn | works, but something useful is out of reach (for example the journal is not readable) |
| missing | a feature cannot work until you fix it; the report says how |

## 4. What detection cannot decide

The last section of the report counts apps with **no clear group**: their first category is a technical tag (a toolkit name, for
example) or they list none. For each of them:

1. if the entry lists a standard main category anywhere in `Categories`, a rule names the group (`rule: the app's own categories`);
2. otherwise the app is a candidate for the assistant, which may be asked to choose from a closed list of group names.

That second step, and how its answer is checked, is described in [Deterministic first, assistant second](doc:03-deterministic-vs-ai).

## 5. Adding a probe

1. Write the lab test first (see [Testing](doc:05-testing)): what should the probe say on a machine that has the thing, and on
   one that does not?
2. Add one small function to `detect.py` that returns `{id, title, status, detail, fix}` and add it to `run()`.
3. Keep it read-only, give it a timeout, and make "not installed" an answer (`missing` or `info`), never a crash.
