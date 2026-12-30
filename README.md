# AppDeck

A small local web page (Python standard library only, no installs) that lists the apps and services on this
machine, shows which are running, starts and stops them, and remembers what you use.

    python3 server.py        # then open http://127.0.0.1:8000/
    python3 detect.py        # what this computer has, before you start (also in the page: Help)

It only listens on this computer, and refuses requests that did not come from its own page.

## Where things are

| | |
|---|---|
| `server.py` | the web server: routes and glue |
| `scan.py` | scanning of desktop entries (incl. `Keywords`, `GenericName`) and services |
| `groups.py` | groups: create, rename, delete, move an app; never loses an app |
| `search.py` | installed search by name, or name + description |
| `discover.py` | Discover: installed matches plus links that open in new tabs |
| `associate.py` | filing apps no grouping rule could place: rules first, the assistant only for the rest, every answer validated; it only suggests |
| `detect.py` | read-only checks of what this computer has (`python3 detect.py`, or **Help > Check this computer**) |
| `helpdocs.py` + `docs/` | the training guides, opened from **Help** in the sidebar: how to detect a machine and rebuild this launcher on another one |
| `ai.py` | the assistant: a local model server or your Claude subscription, answering from evidence the launcher gathers |
| `procs.py` | recognising an app's processes by name, and stopping them safely (never `pkill`) |
| `drives.py` | which drive an app lives on; launchers whose file or drive is gone ("Missing") |
| `details.py` `webdetails.py` `webfetch.py` | what an app is: package data first, public web pages only on request (https only, no private addresses) |
| `updates.py` | read-only update checks for snap, flatpak and apt; the launcher never installs anything by itself |
| `icons.py` | real app icons, your uploads and emoji overrides |
| `logwatch.py` | after an app is powered on, watches the Ubuntu logs and keeps related warnings/errors |
| `usage.py` | the launch log and the "frequently opened" list |
| `db.py` `migrate.py` `settings_store.py` | the single database, the one-time migration of the old files, settings validation |
| `index.html` + `static/` | the page. `static/ext-*.js` extend it (tiles, bar, sidebar, details, icons, ...) |
| `tests/` | real tests, no mocks: see `tests/README.md` |

## Principles
- **Organize, don't host.** The launcher lists, groups, describes and searches what is on this computer. Anything outside it
  (Snap Store, Flathub, GitHub, web search, ...) is a link that opens in a **new browser tab** with the search filled in. Nothing
  external is embedded or rendered inside the page.
- **Search modes:** Name, Name + description, Discover, Ask AI.
- **The assistant only reads and explains.** The launcher gathers the evidence (your apps, optionally this computer's package lists)
  with plain code; the model reads it and answers. It never launches, installs or changes anything. A local model server (Ollama,
  llama.cpp, ...) or your Claude subscription (`claude -p`, tools off) can be used; no API keys. A key may only be referenced by the
  *name* of an environment variable. Anything that leaves this computer needs your consent first (Settings > Assistant).
- **Groups:** create, rename and delete in Edit mode; move an app by dragging its tile or with the Group selector in its details.
  "Original (automatic)" puts it back where the desktop entry says.

## Data: one SQLite database

Everything the launcher remembers lives in **`data/launcher.sqlite`** (permissions 0600, WAL mode, versioned schema):

| table | holds |
|---|---|
| `settings`, `process_match` | your settings; per app, the process names that tell it is running |
| `icon_overrides` | an emoji, or an uploaded image's name, per app |
| `update_state` | the latest update check (and any explicit apply) per app |
| `details_cache`, `details_overrides` | looked-up details with their time; the homepage link you saved |
| `runtime_state` | what the launcher itself started |
| `launch_events`, `launch_summary` | the launch log and its per-app summary (drives "Frequent" and "Top used") |
| `log_sessions`, `log_entries` | every log watch and the warnings/errors it kept |
| `groups`, `app_groups`, `group_aliases` | your groups, which app is moved where, renamed original categories |
| `ai_chats`, `ai_messages` | assistant conversations and the evidence each answer used |
| `meta` | migration marker, time of the last full update check |

Beside it in `data/`: `applications/<app>/history.jsonl` (a readable copy of each app's log history),
`icons/` (uploaded images) and `legacy/` (the old JSON files, moved there by the migration, never deleted).

Add a table or column by appending a migration to `MIGRATIONS` in `db.py`; `PRAGMA user_version` does the rest.

### Migration
Earlier versions kept state in JSON files next to the code. On first start the server imports them into the database
(`migrate.py`), checks the row counts, and only then moves the old files into `data/legacy/<time>/`. A file that does
not parse is left exactly where it is and reported in the log. It runs once (marker `migrated_json_v1`).

## Testing
`python3 -I tests/lab_<name>.py` starts its own server copy on a private port with a throwaway data folder.
`tests/README.md` lists what each one touches. Never add a test that applies an update, changes a mount, or signals a
process the test did not start itself.
