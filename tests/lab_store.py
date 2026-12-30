"""Real test of the consolidated database (db.py) and the one-time migration (migrate.py).
Uses throwaway folders only, plus READ-ONLY copies of the launcher's real legacy files when they exist."""
import json, os, shutil, sqlite3, stat, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import db, migrate  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:220]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def tmp(prefix):
    return Path(tempfile.mkdtemp(prefix=f"launcher-store-{prefix}-"))


# ------------------------------------------------------------------ the database API
d = tmp("db")
s = db.get(d)
check("schema version recorded", s.query("PRAGMA user_version")[0][0] == db.SCHEMA_VERSION)
check("WAL mode", s.query("PRAGMA journal_mode")[0][0] == "wal")
check("database file is private (0600)", stat.S_IMODE(os.stat(s.path).st_mode) == 0o600)
s.settings_apply({"log_watch_seconds": 30, "process_match": {"a": {"names": ["x"], "cmdline_contains": [], "untracked": True}}})
s.settings_apply({"status_poll_seconds": 7})
got = s.settings_all()
check("saving one setting keeps the others and the process names", got["log_watch_seconds"] == 30 and got["status_poll_seconds"] == 7 and got["process_match"]["a"]["untracked"] is True, got)
s.settings_apply({"process_match": {"b": {"names": ["y"], "cmdline_contains": ["z"], "untracked": False}}})
check("process_match merges app by app (the others are kept)", sorted(s.settings_all()["process_match"]) == ["a", "b"])
s.settings_apply({"process_match": {"a": None}})
check("null forgets one app's override", list(s.settings_all()["process_match"]) == ["b"])
s.settings_apply({"process_match": {"b": {"names": [], "cmdline_contains": [], "untracked": False}}})
check("an all-empty spec also means no override", s.settings_all()["process_match"] == {})
s.icon_set("fox", "🦊"); s.icon_set("up", {"type": "file", "name": "up.png"})
check("icon overrides keep their two shapes", s.icon_overrides() == {"fox": "🦊", "up": {"type": "file", "name": "up.png"}}, s.icon_overrides())
check("removing an icon override", "fox" not in s.icon_remove("fox"))
s.update_set("appone", {"update_available": False, "checked_at": 1.0}); s.update_note_apply("appone", {"ok": False, "cmd": "x"})
check("update state keeps the check next to the apply note", s.updates_all()["appone"]["last_apply"]["cmd"] == "x" and s.updates_all()["appone"]["update_available"] is False)
s.details_set("app:fox", {"fetched_at": 5.0, "summary": "s"}); s.details_set("web:app:fox", {"fetched_at": 6.0})
s.details_drop("app:fox", "web:app:fox")
check("details cache drop", s.details_get("app:fox") is None)
s.homepage_set("fox", "https://example.org"); check("saved link", s.homepage_get("fox") == "https://example.org")
s.homepage_set("fox", ""); check("saved link cleared", s.homepage_get("fox") is None)
s.runtime_set("p", "app", 123); check("runtime state", s.runtime_all()["p"]["pid"] == 123); s.runtime_pop("p"); check("runtime pop", s.runtime_all() == {})
s.log_session_start("fox", "S1", "launch", 100.0, 60, ["fox"], ["/var/log/syslog"])
s.log_entries_add("fox", "S1", [{"ts": 101.0, "level": "error", "source": "journal", "reason": "ident", "message": "boom", "key": "k1", "ident": "fox", "pid": "9"}])
s.log_session_end("fox", "S1", {"ended": 160.0, "entries": 1, "errors": 1, "warnings": 0, "truncated": False, "sources": {"journal": 1}, "cancelled": False, "repeats": []})
s.log_session_start("fox", "S2", "detected", 200.0, 60, [], [])      # unfinished
hist = s.log_history("fox")
check("history keeps the viewer's record shapes, in order", [r["type"] for r in hist] == ["session_start", "entry", "session_end", "session_start"], [r["type"] for r in hist])
check("entry extras come back (ident/pid)", hist[1]["ident"] == "fox" and hist[1]["pid"] == "9")
check("badge summary only counts finished watches", s.log_last_summaries()["fox"]["session"] == "S1")

# ------------------------------------------------------------------ migration of a realistic old layout
legacy = tmp("legacy")
data = tmp("data")
(legacy / "settings.json").write_text(json.dumps({"process_match": {"app_one": {"names": ["appone"], "cmdline_contains": [], "untracked": False}}, "log_watch_seconds": 45, "bogus_key": 1}))
(legacy / "icons.json").write_text(json.dumps({"a": "🔥", "b": {"type": "file", "name": "b.png"}}))
(legacy / "update-state.json").write_text(json.dumps({"app_one": {"ok": True, "update_available": False, "checked_at": 12.5}, "old": {"ok": False, "cmd": "sudo snap refresh old", "at": 3.0}}))
(legacy / "update-meta.json").write_text(json.dumps({"last_full_check": 1234.5}))
(legacy / "details-cache.json").write_text(json.dumps({"app:a": {"fetched_at": 50.0, "summary": "A"}, "web:app:a": {"fetched_at": 60.0, "pages": []}}))
(legacy / "details-overrides.json").write_text(json.dumps({"a": {"homepage": "https://github.com/o/r"}}))
(legacy / "runtime-state.json").write_text(json.dumps({"a": {"running": True, "pid": 1, "kind": "app", "started_at": 1.0}}))
(legacy / "icons").mkdir(); (legacy / "icons" / "b.png").write_bytes(b"\x89PNG\r\n\x1a\n")
con = sqlite3.connect(legacy / "usage.sqlite")
con.executescript("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, app_id TEXT, kind TEXT, trigger TEXT);"
                  "CREATE TABLE summary (app_id TEXT PRIMARY KEY, kind TEXT, opens INTEGER, last_open REAL);")
con.executemany("INSERT INTO events (ts, app_id, kind, trigger) VALUES (?,?,?,?)", [(10, "a", "app", "launch"), (20, "a", "app", "launch"), (30, "b", "app", "detected")])
con.executemany("INSERT INTO summary VALUES (?,?,?,?)", [("a", "app", 2, 20), ("b", "app", 1, 30)]); con.commit(); con.close()
(app := legacy / "applications" / "a").mkdir(parents=True)
(app / "history.1.jsonl").write_text(json.dumps({"type": "session_start", "session": "OLD", "started": 1.0, "trigger": "launch", "seconds": 60, "terms": ["a"], "text_logs": []}) + "\n" +
                                      json.dumps({"type": "entry", "session": "OLD", "ts": 2.0, "level": "warning", "source": "journal", "reason": "ident", "message": "old warning", "key": "k0"}) + "\n" +
                                      json.dumps({"type": "session_end", "session": "OLD", "ended": 3.0, "entries": 1, "errors": 0, "warnings": 1, "truncated": False, "sources": {"journal": 1}, "cancelled": False, "repeats": []}) + "\n")
(app / "history.jsonl").write_text("not json at all\n" + json.dumps({"type": "session_start", "session": "NEW", "started": 100.0, "trigger": "detected", "seconds": 30, "terms": [], "text_logs": []}) + "\n" +
                                    json.dumps({"type": "entry", "session": "NEW", "ts": 101.0, "level": "error", "source": "syslog", "reason": "message", "message": "new error", "file": "/var/log/syslog"}) + "\n")
(app / "last.json").write_text("{}")
before_files = sorted(p.name for p in legacy.iterdir())

store = db.get(data)
rep = migrate.run(store, data, legacy)
check("migration reports done", rep["status"] == "done", rep)
c = rep["counts"]
check("every kind of record was counted", c == {"settings": 1, "process_match": 1, "icon_overrides": 2, "update_state": 2, "details_cache": 2, "details_overrides": 1,
                                                  "launch_events": 3, "launch_summary": 2, "log_sessions": 2, "log_entries": 2}, c)
check("invalid setting skipped and reported, valid kept", store.settings_all()["log_watch_seconds"] == 45 and any("bogus_key" in n for n in rep["notes"]), rep["notes"])
check("process names imported", store.settings_all()["process_match"]["app_one"]["names"] == ["appone"])
check("icon overrides imported with both shapes", store.icon_overrides() == {"a": "🔥", "b": {"type": "file", "name": "b.png"}})
check("last full check kept in meta", store.meta_get("last_full_check") == 1234.5)
check("saved link imported", store.homepage_get("a") == "https://github.com/o/r")
check("launch summary matches the old one", store.query("SELECT opens FROM launch_summary WHERE app_id='a'")[0][0] == 2)
h = store.log_history("a")
check("rotated + current history both imported, corrupt line skipped", [r["type"] for r in h] == ["session_start", "entry", "session_end", "session_start", "entry"], [r["type"] for r in h])
check("old files MOVED to legacy/, not deleted", (data / "legacy").is_dir() and any((data / "legacy").rglob("icons.json")) and not (legacy / "icons.json").exists())
check("runtime-state archived, not imported (it is transient)", store.runtime_all() == {} and any((data / "legacy").rglob("runtime-state.json")))
check("applications/ and icons/ moved into the data dir", (data / "applications" / "a" / "history.jsonl").exists() and (data / "icons" / "b.png").exists() and not (legacy / "applications").exists())
check("running it again does nothing", migrate.run(store, data, legacy)["status"] == "already")
before = store.count("log_entries")
migrate.run(store, data, legacy)
check("...and adds no duplicates", store.count("log_entries") == before)

# ------------------------------------------------------------------ a corrupt file is left alone; a bad record rolls everything back
legacy2, data2 = tmp("legacy2"), tmp("data2")
(legacy2 / "icons.json").write_text("{ this is not json")
(legacy2 / "update-state.json").write_text(json.dumps({"x": {"ok": True}}))
store2 = db.get(data2)
rep2 = migrate.run(store2, data2, legacy2)
check("corrupt icons.json skipped, left in place, reported", rep2["status"] == "done" and (legacy2 / "icons.json").exists() and any("icons.json" in n for n in rep2["notes"]), rep2)
check("the good file was still imported and moved", store2.count("update_state") == 1 and not (legacy2 / "update-state.json").exists())

legacy3, data3 = tmp("legacy3"), tmp("data3")
(legacy3 / "icons.json").write_text(json.dumps({"keep": "🔥"}))
(a3 := legacy3 / "applications" / "z").mkdir(parents=True)
(a3 / "history.jsonl").write_text(json.dumps({"type": "session_start", "session": "S", "started": 1.0}) + "\n" +
                                   json.dumps({"type": "entry", "session": "S", "ts": 2.0, "level": "error", "message": {"cannot": "be stored"}}) + "\n")
store3 = db.get(data3)
try:
    migrate.run(store3, data3, legacy3); raised = False
except Exception:
    raised = True
check("a record that cannot be stored aborts the migration", raised)
check("...nothing was imported (rolled back)", store3.count("icon_overrides") == 0 and store3.count("log_sessions") == 0)
check("...nothing was moved or deleted", (legacy3 / "icons.json").exists() and (a3 / "history.jsonl").exists())
check("...and no 'migrated' marker was written", store3.meta_get(migrate.MARKER) is None)

# ------------------------------------------------------------------ the launcher's own real data (a copy; read-only on the original)
real = [f for f in ("icons.json", "update-state.json", "details-cache.json", "usage.sqlite") if (ROOT / f).exists()]
if real:
    legacy4, data4 = tmp("real-legacy"), tmp("real-data")
    for f in real:
        shutil.copy2(ROOT / f, legacy4 / f)
    if (ROOT / "applications").is_dir():
        shutil.copytree(ROOT / "applications", legacy4 / "applications")
    rep4 = migrate.run(db.get(data4), data4, legacy4)
    src_cache = len(json.loads((ROOT / "details-cache.json").read_text())) if (ROOT / "details-cache.json").exists() else 0
    check("real data: migrated cleanly, counts match the files", rep4["status"] == "done" and rep4["counts"].get("details_cache", 0) == src_cache, rep4)
    check("real data: the original files were not touched", all((ROOT / f).exists() for f in real))

print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
