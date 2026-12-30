# Lab tests (real, no mocks)

Each script starts its OWN server copy on a private port with a throwaway data folder, drives it over HTTP, and exits 0 only if every check passed.
Run one with `python3 -I tests/lab_<name>.py`.

| script | covers | touches |
|---|---|---|
| lab_logwatch.py | per-app log watch + history files, settings, 'detected' trigger | writes real warnings to the journal via `logger` (tag `labwatch`); starts/stops its own `sleep` processes |
| lab_drives.py | drive grouping, Missing tab data, launch refusal, re-scan | throwaway .desktop files; reads /proc/self/mountinfo |
| lab_icons.py | icon lookup, serving headers, uploads (incl. hostile), overrides | throwaway icon files |
| lab_details.py | details tier 1 (snap/flatpak/deb/service/manual) | READ-ONLY commands against this machine's real apps |
| lab_updates.py | update checks + scheduler (takes ~100 s) | READ-ONLY listings (snap/flatpak/apt); never applies an update |
| lab_web.py | tier-2 web lookup | a few real public pages (snapcraft.io, flathub.org, github.com) |
| lab_usage.py | launch log (SQLite) + frequent list, GNOME-usage seed, 'detected' opens | throwaway SQLite files; starts/stops only its own processes |
| lab_store.py | the database (db.py) and the one-time migration, incl. corrupt files and a forced rollback | throwaway folders + read-only copies of the launcher's own legacy files |
| lab_procs.py | process recognition, stop-by-name and its safety rules (needs the extra argument `labprocs-selftest-token`) | only processes it started itself (renamed copies of bash, own process groups) |
| lab_groups.py | groups: create, rename, delete, move an app, "back to original", rules that never lose an app | throwaway data folder and .desktop files only |
| lab_scan.py | desktop-file scanning: a later directory's `.desktop` file replaces the same-named one from an earlier directory (XDG rule) | throwaway .desktop files only |
| lab_search.py | installed search (`/api/search`, name and name + description modes) | throwaway .desktop files only |
| lab_discover.py | Discover: installed matches plus the 8 new-tab links (`/api/discover`); builds links without using the network | throwaway .desktop files only |
| lab_ai.py | the assistant backend (`/api/ai/*`): settings, consent gate, evidence, chat storage, one real `claude -p` answer; with `LAUNCHER_TEST_MODEL_URL=http://127.0.0.1:<port>/v1` set to a server YOU chose, a real answer from it | the Claude CLI once; the model server only when you opt in (never auto-detected: some servers load a huge model when asked) |
| lab_associate.py | filing suggestions (`/api/associate`): the rules, validation of a model's reply (good, malformed, hostile), consent, unreachable model, "nothing moves until you press Move" | throwaway data; a tiny local server that supplies only the model's words; a real model only with `LAUNCHER_TEST_MODEL_URL` |
| lab_detect.py | `detect.py`: report shape, freedesktop folder order, privacy of the report, unwritable folder, busy port, `/api/detect` + "needs judgment", command line | read-only probes; throwaway folders |
| lab_help.py | the Help guides: what `/api/docs` serves, path-traversal attempts, links between guides, the page loads the Help script | throwaway data and .desktop files only |
| lab_privacy.py | the audit before publishing: no file contains this computer's user, home folder, host name, drive labels, installed-app ids, keys or addresses | reads the published files and this machine's identity, read-only |

Full regression, from the project folder: `for t in tests/lab_*.py; do python3 -I $t; done` (remember the extra argument for `lab_procs.py`).
`lab_updates.py` takes ~100 s, `lab_web.py` needs internet and can flake on a 5xx from snapcraft.io (re-run before suspecting code).
Do not edit `server.py` while a suite runs: each test starts a fresh server from the current file.

Never add a test that applies an update, mounts/unmounts a drive, or signals a process the test did not start.
`lab_logwatch.py` leaves no process behind (its helper runs in its own process group and is killed as a group).
