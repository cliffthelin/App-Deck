"""One-time migration of the launcher's old scattered files into launcher.sqlite.

Old layout (everything beside the code):
    settings.json  icons.json  update-state.json  update-meta.json  details-cache.json
    details-overrides.json  runtime-state.json  usage.sqlite  applications/<id>/history.jsonl  icons/
New layout (everything under <project>/data):
    launcher.sqlite   applications/<id>/history.jsonl (kept: the readable per-app record)   icons/   legacy/

Rules:
  * Nothing is deleted. After the database is committed and verified, the old JSON files and usage.sqlite
    are MOVED into data/legacy/<timestamp>/; applications/ and icons/ are moved into data/.
  * It runs once (marker "migrated_json_v1" in the meta table) and can be run again safely.
  * A file that does not parse is skipped and left exactly where it is; the problem is recorded in the report.
  * Row counts are compared with what was read from the files before the transaction commits;
    any mismatch rolls the whole import back and moves nothing.
"""

import json
import shutil
import sqlite3
import time
from pathlib import Path

import settings_store

MARKER = "migrated_json_v1"
JSON_FILES = ("settings.json", "icons.json", "update-state.json", "update-meta.json",
              "details-cache.json", "details-overrides.json", "runtime-state.json")


class MigrationError(Exception):
    pass


def _read_json(path: Path, notes: list):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        notes.append(f"{path.name}: unreadable ({exc}); left in place")
        return None
    if not isinstance(data, dict):
        notes.append(f"{path.name}: not a JSON object; left in place")
        return None
    return data


def _history_records(app_dir: Path, notes: list):
    """All parseable records of one app's history, oldest first (rotated file first)."""
    records = []
    for name in ("history.1.jsonl", "history.jsonl"):
        f = app_dir / name
        if not f.exists():
            continue
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            notes.append(f"{app_dir.name}/{name}: unreadable ({exc})")
            continue
        for ln in lines:
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("session"):
                records.append(rec)
    return records


def _plan(legacy: Path, notes: list):
    """Read everything that will be imported (no writes yet)."""
    plan = {"json": {}, "files_to_move": [], "usage": None, "history": {}}
    for name in JSON_FILES:
        f = legacy / name
        if f.exists():
            data = _read_json(f, notes)
            if data is not None:
                plan["json"][name] = data
                plan["files_to_move"].append(f)
    u = legacy / "usage.sqlite"
    if u.exists():
        try:
            con = sqlite3.connect(f"file:{u}?mode=ro", uri=True, timeout=5)
            try:
                plan["usage"] = {
                    "events": con.execute("SELECT ts, app_id, kind, trigger FROM events ORDER BY id").fetchall(),
                    "summary": con.execute("SELECT app_id, kind, opens, last_open FROM summary").fetchall(),
                }
            finally:
                con.close()
            plan["files_to_move"] += [p for p in (u, legacy / "usage.sqlite-wal", legacy / "usage.sqlite-shm") if p.exists()]
        except sqlite3.Error as exc:
            notes.append(f"usage.sqlite: unreadable ({exc}); left in place")
    apps_dir = legacy / "applications"
    if apps_dir.is_dir():
        for d in sorted(p for p in apps_dir.iterdir() if p.is_dir()):
            plan["history"][d.name] = _history_records(d, notes)
    return plan


def _import(store, plan, notes) -> dict:
    counts = {}
    with store.tx() as con:
        # --- settings (+ per-app process names): only valid keys; bad ones are reported, not guessed at
        s = plan["json"].get("settings.json")
        if s is not None:
            clean = {}
            for key, value in s.items():
                try:
                    clean.update(settings_store.validate_settings({key: value}))
                except ValueError as exc:
                    notes.append(f"settings.json: skipped '{key}' ({exc})")
            for key, value in clean.items():
                if key == "process_match":
                    con.executemany("INSERT OR REPLACE INTO process_match (app_id, names, cmdline_contains, untracked) VALUES (?, ?, ?, ?)",
                                    [(a, json.dumps(v["names"]), json.dumps(v["cmdline_contains"]), 1 if v["untracked"] else 0)
                                     for a, v in value.items()])
                else:
                    con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
            counts["settings"] = len([k for k in clean if k != "process_match"])
            counts["process_match"] = len(clean.get("process_match", {}))
        # --- icon overrides
        icons = plan["json"].get("icons.json")
        if icons is not None:
            rows = []
            for app_id, v in icons.items():
                if isinstance(v, str) and v:
                    rows.append((app_id, "emoji", v))
                elif isinstance(v, dict) and v.get("type") == "file" and isinstance(v.get("name"), str):
                    rows.append((app_id, "file", v["name"]))
            con.executemany("INSERT OR REPLACE INTO icon_overrides (app_id, kind, value) VALUES (?, ?, ?)", rows)
            counts["icon_overrides"] = len(rows)
        # --- update state + when the last full check ran
        upd = plan["json"].get("update-state.json")
        if upd is not None:
            rows = [(a, json.dumps(e), e.get("checked_at") if isinstance(e, dict) else None) for a, e in upd.items() if isinstance(e, dict)]
            con.executemany("INSERT OR REPLACE INTO update_state (app_id, data, checked_at) VALUES (?, ?, ?)", rows)
            counts["update_state"] = len(rows)
        meta = plan["json"].get("update-meta.json")
        if meta and "last_full_check" in meta:
            con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('last_full_check', ?)", (json.dumps(meta["last_full_check"]),))
        # --- details cache + saved links
        dc = plan["json"].get("details-cache.json")
        if dc is not None:
            rows = [(k, json.dumps(e), e.get("fetched_at") or time.time()) for k, e in dc.items() if isinstance(e, dict)]
            con.executemany("INSERT OR REPLACE INTO details_cache (cache_key, data, fetched_at) VALUES (?, ?, ?)", rows)
            counts["details_cache"] = len(rows)
        do = plan["json"].get("details-overrides.json")
        if do is not None:
            rows = [(a, v["homepage"]) for a, v in do.items() if isinstance(v, dict) and v.get("homepage")]
            con.executemany("INSERT OR REPLACE INTO details_overrides (app_id, homepage) VALUES (?, ?)", rows)
            counts["details_overrides"] = len(rows)
        # --- the old launch log
        if plan["usage"] is not None:
            con.executemany("INSERT INTO launch_events (ts, app_id, kind, trigger) VALUES (?, ?, ?, ?)", plan["usage"]["events"])
            for app_id, kind, opens, last_open in plan["usage"]["summary"]:
                con.execute("""INSERT INTO launch_summary (app_id, kind, opens, last_open) VALUES (?, ?, ?, ?)
                               ON CONFLICT(app_id) DO UPDATE SET opens = opens + excluded.opens,
                                   last_open = MAX(last_open, excluded.last_open)""", (app_id, kind, opens, last_open))
            counts["launch_events"] = len(plan["usage"]["events"])
            counts["launch_summary"] = len(plan["usage"]["summary"])
        # --- per-app log history
        n_sessions = n_entries = 0
        for app_id, records in plan["history"].items():
            starts = {r["session"]: r for r in records if r.get("type") == "session_start"}
            ends = {r["session"]: r for r in records if r.get("type") == "session_end"}
            for r in records:
                if r.get("type") == "entry" and r["session"] not in starts:     # no start record: keep the entries anyway
                    starts[r["session"]] = {"started": r.get("ts", 0), "trigger": None, "seconds": None, "terms": [], "text_logs": []}
            for session, st in starts.items():
                en = ends.get(session)
                con.execute("""INSERT OR REPLACE INTO log_sessions (app_id, session, trigger, started, ended, seconds, errors, warnings,
                                   entries, truncated, cancelled, terms, text_logs, sources, repeats) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (app_id, session, st.get("trigger"), st.get("started", 0), en["ended"] if en else None, st.get("seconds"),
                             en.get("errors", 0) if en else 0, en.get("warnings", 0) if en else 0, en.get("entries", 0) if en else 0,
                             1 if en and en.get("truncated") else 0, 1 if en and en.get("cancelled") else 0,
                             json.dumps(st.get("terms", [])), json.dumps(st.get("text_logs", [])),
                             json.dumps(en.get("sources", {})) if en else None, json.dumps(en.get("repeats", [])) if en else None))
                n_sessions += 1
            for r in records:
                if r.get("type") == "entry" and "level" in r and "message" in r and "ts" in r:
                    extra = {k: v for k, v in r.items() if k not in ("type", "session", "ts", "level", "source", "reason", "message", "key")}
                    con.execute("""INSERT INTO log_entries (app_id, session, ts, level, source, reason, message, key, extra)
                                   VALUES (?,?,?,?,?,?,?,?,?)""",
                                (app_id, r["session"], r["ts"], r["level"], r.get("source"), r.get("reason"), r["message"],
                                 r.get("key"), json.dumps(extra)))
                    n_entries += 1
        counts["log_sessions"] = n_sessions
        counts["log_entries"] = n_entries
        # --- verify before the transaction commits
        expect_entries = sum(1 for recs in plan["history"].values() for r in recs
                             if r.get("type") == "entry" and "level" in r and "message" in r and "ts" in r)
        got = con.execute("SELECT COUNT(*) FROM log_entries").fetchone()[0]
        if got != expect_entries:
            raise MigrationError(f"log entries: read {expect_entries} from the files, database has {got}")
        if plan["usage"] is not None:
            got_ev = con.execute("SELECT COUNT(*) FROM launch_events").fetchone()[0]
            if got_ev != len(plan["usage"]["events"]):
                raise MigrationError(f"launch events: read {len(plan['usage']['events'])}, database has {got_ev}")
        con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    (MARKER, json.dumps({"at": time.time(), "counts": counts, "notes": notes})))
    return counts


def _move_old_files(plan, legacy: Path, data_dir: Path, notes: list):
    """After the commit: nothing is deleted, only moved."""
    stamp = time.strftime("%Y%m%dT%H%M%S")
    dest = data_dir / "legacy" / stamp
    for f in plan["files_to_move"]:
        try:
            dest.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(dest / f.name))
        except OSError as exc:
            notes.append(f"could not move {f.name} to legacy/: {exc}")
    if legacy.resolve() != data_dir.resolve():          # the old layout kept these beside the code
        for name in ("applications", "icons"):
            src, dst = legacy / name, data_dir / name
            if src.is_dir():
                try:
                    if dst.exists():
                        for item in src.iterdir():
                            shutil.move(str(item), str(dst / item.name))
                        src.rmdir()
                    else:
                        shutil.move(str(src), str(dst))
                except OSError as exc:
                    notes.append(f"could not move {name}/ into data/: {exc}")


def run(store, data_dir, legacy_dir) -> dict:
    """Migrate once. Returns {"status": "done"|"already"|"nothing", "counts": ..., "notes": [...]}."""
    data_dir, legacy = Path(data_dir), Path(legacy_dir)
    prior = store.meta_get(MARKER)
    if prior:
        return {"status": "already", "counts": prior.get("counts", {}), "notes": prior.get("notes", [])}
    notes = []
    plan = _plan(legacy, notes)
    if not (plan["json"] or plan["usage"] or plan["history"]):
        store.meta_set(MARKER, {"at": time.time(), "counts": {}, "notes": notes})
        return {"status": "nothing", "counts": {}, "notes": notes}
    counts = _import(store, plan, notes)                 # raises (and rolls back) on any mismatch
    _move_old_files(plan, legacy, data_dir, notes)
    store.meta_set(MARKER, {"at": time.time(), "counts": counts, "notes": notes})
    return {"status": "done", "counts": counts, "notes": notes}
