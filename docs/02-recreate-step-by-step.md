# Recreate it step by step

> The build order for a fresh machine, with the check that proves each step before you move on.

Do the steps in order. Each one is small, uses only the Python standard library, and ends with a test that runs against a throwaway
server and made-up desktop entries, never your real data. Start by running [the detection](doc:01-detect-the-machine) so you know
which of the optional steps your machine can support.

## Before you start

| Choose | How |
|--------|-----|
| A folder for the code | any folder; the code never writes outside its own data folder |
| A data folder | `./data` by default, or `LAUNCHER_DATA_DIR` |
| A port | `8000` by default, or `LAUNCHER_PORT`. The server listens on `127.0.0.1` only |
| Version control | `git init`, and ignore the data folder, databases, notes and any `.env` from the first commit |

## The build order

| Step | Build | It decides, deterministically | You know it works when |
|------|-------|-------------------------------|------------------------|
| 1 | **Read the desktop entries** (`scan.py`) | which entries exist, which folder wins, name, command, categories, icon, the group | `lab_scan.py`: the later folder replaces an earlier file of the same name; a missing folder is skipped; group words |
| 2 | **One database** (`db.py`, `migrate.py`) | where every remembered thing lives: one SQLite file with a version number and numbered migrations | `lab_store.py`: create, migrate, corrupt-file and rollback cases |
| 3 | **A loopback server** (`server.py`) | only requests addressed to `127.0.0.1:<port>` or `localhost:<port>` are served (this blocks DNS-rebinding); one JSON route per feature; bodies are size-limited | `lab_web.py` and every other lab start their own copy |
| 4 | **The page** (`index.html` + `static/ext-*.js`) | nothing: it only shows what the server says. Keep the page and its extension scripts separate so a rewrite of one cannot delete the other | open it in a browser; the console shows no errors |
| 5 | **Groups** (`groups.py`) | the effective group: your move > your rename of a built-in group > the app's own group. No operation can lose an app | `lab_groups.py` |
| 6 | **Running and stopping** (`procs.py`) | which processes belong to an app (conservative, whole-name); stopping re-reads `/proc` at the moment you confirm and refuses anything session-critical. Never `pkill` | `lab_procs.py` (starts only processes it made itself) |
| 7 | **Drives and missing apps** (`drives.py`) | which drive an app is on; why one is missing (`drive_offline` or `file_missing`) | `lab_drives.py` |
| 8 | **Details** (`details.py`, then `webdetails.py`) | where an app came from, its version and description from the package system's own local data; public web pages are read only when you press a button | `lab_details.py`, `lab_web.py` |
| 9 | **Icons, updates, log watch, usage** (`icons.py`, `updates.py`, `logwatch.py`, `usage.py`) | the icon file; whether an update exists (read-only); warnings from the system log after you start an app; what you open most | `lab_icons.py`, `lab_updates.py`, `lab_logwatch.py`, `lab_usage.py` |
| 10 | **Search and Discover** (`search.py`, `discover.py`) | installed matches by name or name + description; the new-tab links for everything outside the computer | `lab_search.py`, `lab_discover.py` |
| 11 | **The assistant** (`ai.py`, `settings_store.py`) | the evidence it sees (plain code); the consent rule; where its conversations are stored | `lab_ai.py` (the real-model part is opt-in, see [Testing](doc:05-testing)) |
| 12 | **Filing suggestions** (`associate.py`) | the rule-based group for every app that has one; the validation of anything the assistant proposes | `lab_associate.py` |
| 13 | **Detection and Help** (`detect.py`, `helpdocs.py`, `docs/`) | the probes in [Detect the machine](doc:01-detect-the-machine); which guide files may be served | `lab_detect.py`, `lab_help.py` |

## Rules for every step

- Write the lab test first, run it and watch it fail, then write the code.
- A function that cannot decide returns "undetermined" (an empty value, never a guess). The caller decides what to do next.
- Nothing runs a command taken from the page. Routes that start something take an app **id**, and the server looks the command up itself.
- Commands that read the machine have a timeout and treat "not installed" as an answer.
- Never delete or overwrite the user's data to make a migration easy: move old files aside and keep them.

## Rebuilding with an AI coding assistant

Give it these guides in order, one step at a time. For each step ask for the test first, then the smallest code that passes it, and
do not let it move on while the previous step's lab is red. Tell it which parts must stay deterministic (everything in the
"It decides" column) and that the only place a model may be asked anything is the assistant (step 11) and filing suggestions
(step 12), through the checks described in [Deterministic first, assistant second](doc:03-deterministic-vs-ai).
