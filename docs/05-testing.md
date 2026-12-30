# Testing

> Real labs, no stand-ins: how the tests work, how to run them, and how to add one.

## How a test works

Every suite in `tests/lab_*.py` builds a **lab**: a temporary folder with made-up desktop entries and its own data folder, then starts
its own copy of the server on a private port and talks to it over real HTTP. A test never touches your real data, your real app
list (unless it says so and only reads), or hardware it did not start itself.

| Variable | Used for |
|----------|----------|
| `LAUNCHER_PORT` | the lab server's private port |
| `LAUNCHER_DATA_DIR` | the lab's throwaway data folder |
| `LAUNCHER_APP_DIRS` | the lab's made-up desktop-entry folders (colon separated) |
| `LAUNCHER_EXTRA_MODEL_PORTS` | extra loopback ports to probe for model servers |
| `LAUNCHER_TEST_MODEL_URL` | **opt-in**: a model server you chose, for the real-model checks in `lab_ai.py` |

## Running them

```bash
for t in tests/lab_*.py; do python3 -I $t; done
```

`lab_procs.py` needs one extra argument (`python3 -I tests/lab_procs.py labprocs-selftest-token`). `lab_updates.py` takes about a
minute and a half. `lab_web.py` and parts of `lab_details.py` and `lab_discover.py` read public sites or the package stores; when
one of those is down they **skip or report a clear error**, so a failure there means "look at the network" before "look at the code".

## What each suite proves

| Suite | Proves |
|-------|--------|
| `lab_scan` | the desktop-file folder rule and the group words |
| `lab_store` | the database, migrations, corrupt files and rollback |
| `lab_groups` | create, rename, delete, move, back to original; no app is ever lost |
| `lab_search`, `lab_discover` | installed search, and that Discover only builds new-tab links |
| `lab_drives`, `lab_procs`, `lab_icons` | drives and missing apps, safe process matching and stopping, icon files |
| `lab_details`, `lab_web`, `lab_updates` | where apps came from, public-page lookups on request, read-only update checks |
| `lab_logwatch`, `lab_usage` | log watching after launch, and the launch history |
| `lab_ai` | assistant settings, the consent gate, evidence, conversation storage; with `LAUNCHER_TEST_MODEL_URL`, a real answer |
| `lab_associate` | the filing rules and the validation of an assistant's answer |
| `lab_detect`, `lab_help` | the detection report's shape and privacy, and which guide files may be served |

## Rules

- **No stand-ins for the system under test.** Prove behaviour with a real isolated lab. Parsing and validation functions may be
  tested directly with fixed strings, because they are pure.
- **A test finds, it does not name.** If it needs a snap, a flatpak or a mounted drive, it looks for one on the machine and skips
  when there is none. It never names an app, a user or a drive label.
- **Real-model tests are opt-in and watched.** Pick the server yourself with `LAUNCHER_TEST_MODEL_URL`. Nothing auto-selects a
  server, because the usual fallback can load a model that freezes a small machine.
- **Never edit the code while a suite runs.** Each test starts a fresh server from the current files.
- **Clean up helpers.** Start helper processes in their own session and kill their process group when the test ends.

## Adding a test

1. Copy the header of a small suite such as `tests/lab_scan.py` (`check()` prints `PASS`/`FAIL`, the file exits non-zero on any failure).
2. Build the lab, write the checks, run it and watch it fail for the right reason.
3. Write the code, run it again, then run the whole set.
