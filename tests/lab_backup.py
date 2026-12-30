"""Export / import of settings + customizations, tracked-app merging and the remembered page state.
Module checks first, then end-to-end over HTTP on a private port with throwaway data."""
import base64, json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import backup, db, icons  # noqa: E402

fails = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:300]}]" if detail and not cond else ""))
    if not cond: fails.append(name)

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 64).decode()

def fill(store, data):
    store.settings_apply({"log_watch_seconds": 33, "update_scan": "weekly", "ui_state": {"filters": ["@settings"], "query": "fox", "scroll": 120},
                          "process_match": {"fox": {"names": ["foxbin"], "cmdline_contains": ["--x"], "untracked": False}}})
    store.icon_set("fox", "🦊")
    store.icon_set("bear", icons.store_upload(data, "bear", PNG))
    with store.tx() as con:
        con.execute("INSERT INTO groups (name, position, created) VALUES ('Work', 1, 1.0)")
        con.execute("INSERT INTO app_groups (app_id, group_name) VALUES ('fox', 'Work')")
        con.execute("INSERT INTO group_aliases (original, name) VALUES ('Utility', 'Tools')")
    store.homepage_set("fox", "https://example.org/fox")
    store.details_set("app:fox", {"fetched_at": 5.0, "summary": "s"})
    store.update_set("fox", {"update_available": False, "checked_at": 2.0})

a = Path(tempfile.mkdtemp(prefix="backup-a-")); sa = db.get(a); fill(sa, a)
doc = backup.export_doc(sa, a)
check("export is plain JSON with the format marker", json.loads(json.dumps(doc))["format"] == backup.FORMAT and doc["version"] == 1)
check("export holds uploaded image bytes", doc["icons"]["files"].get("bear") == PNG and doc["icons"]["emoji"] == {"fox": "🦊"})
check("export has no history/chats", set(doc) == {"format", "version", "exported_at", "settings", "process_match", "icons", "groups", "links", "found"})

b = Path(tempfile.mkdtemp(prefix="backup-b-")); sb = db.get(b)
res = backup.import_doc(sb, b, json.loads(json.dumps(doc)))
got = sb.settings_all()
check("import restores settings, ui state and tracked apps", got["log_watch_seconds"] == 33 and got["update_scan"] == "weekly"
      and got["ui_state"]["query"] == "fox" and got["process_match"]["fox"]["names"] == ["foxbin"], got)
ov = sb.icon_overrides()
check("import restores emoji and uploaded icon file", ov["fox"] == "🦊" and ov["bear"]["type"] == "file" and icons.override_file(b, ov, "bear") is not None, ov)
check("import restores groups, moves, renames, links, lookups",
      sb.query("SELECT group_name FROM app_groups WHERE app_id='fox'") == [("Work",)] and sb.query("SELECT name FROM group_aliases")[0][0] == "Tools"
      and sb.homepage_get("fox") == "https://example.org/fox" and sb.details_get("app:fox")["summary"] == "s" and sb.updates_all()["fox"]["checked_at"] == 2.0)
check("export -> import -> export is stable", {k: v for k, v in backup.export_doc(sb, b).items() if k != "exported_at"} == {k: v for k, v in doc.items() if k != "exported_at"})

# merge keeps what is there; replace removes what the file does not have
sb.settings_apply({"process_match": {"extra": {"names": ["e"], "cmdline_contains": [], "untracked": False}}})
backup.import_doc(sb, b, doc)
check("merge keeps apps that are not in the file", set(sb.settings_all()["process_match"]) == {"fox", "extra"})
backup.import_doc(sb, b, doc, replace=True)
check("replace removes apps that are not in the file", set(sb.settings_all()["process_match"]) == {"fox"})

# bad input is skipped and reported, never half-applied
bad = {"format": backup.FORMAT, "version": 1, "settings": {"log_watch_seconds": 99999, "status_poll_seconds": 9, "nope": 1},
       "links": {"x": "http://insecure.example"}, "icons": {"emoji": {"": "x", "ok": "🙂"}, "files": {"zz": base64.b64encode(b"not an image").decode()}},
       "groups": {"custom": [{"name": "@all"}, {"name": "Fine"}]}}
c = Path(tempfile.mkdtemp(prefix="backup-c-")); sc = db.get(c)
r = backup.import_doc(sc, c, bad)
check("valid parts imported, invalid parts skipped with notes",
      sc.settings_all()["status_poll_seconds"] == 9 and "log_watch_seconds" not in sc.settings_all() and sc.homepage_get("x") is None
      and sc.icon_overrides() == {"ok": "🙂"} and [n for (n,) in sc.query("SELECT name FROM groups")] == ["Fine"] and len(r["notes"]) >= 5, r)
for name, junk in (("wrong format", {"format": "x"}), ("newer version", {"format": backup.FORMAT, "version": 99}), ("not an object", [1, 2])):
    try: backup.import_doc(sc, c, junk); ok = False
    except ValueError: ok = True
    check(f"refuses {name}", ok)

# ------------------------------------------------------------------ over HTTP
PORT = 18779; BASE = f"http://127.0.0.1:{PORT}"
tmp = Path(tempfile.mkdtemp(prefix="backup-http-"))
env = {**os.environ, "LAUNCHER_PORT": str(PORT), "LAUNCHER_DATA_DIR": str(tmp / "data"), "LAUNCHER_APP_DIRS": str(tmp / "apps")}
(tmp / "apps").mkdir()
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
def req(path, method="GET", body=None, raw=False):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Host": f"127.0.0.1:{PORT}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp: data = resp.read(); return resp.status, (data if raw else json.loads(data)), resp.headers
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"{}"), e.headers
try:
    for _ in range(50):
        try: req("/api/settings"); break
        except Exception: time.sleep(0.2)
    pm = lambda: req("/api/settings")[1]["settings"]["process_match"]
    req("/api/settings", "POST", {"process_match": {"one": {"names": "a, b", "cmdline_contains": "", "untracked": False}}})
    req("/api/settings", "POST", {"process_match": {"two": {"names": ["c"], "cmdline_contains": [], "untracked": True}}})
    check("saving one app keeps the others", sorted(pm()) == ["one", "two"] and pm()["one"]["names"] == ["a", "b"], pm())
    req("/api/settings", "POST", {"process_match": {"one": None}})
    check("null removes just that app", sorted(pm()) == ["two"])
    st, s, _ = req("/api/settings", "POST", {"ui_state": {"filters": ["Games"], "query": "x", "scroll": 40, "search_mode": "desc"}})
    check("ui_state is stored and returned", s["settings"]["ui_state"] == {"filters": ["Games"], "query": "x", "scroll": 40, "search_mode": "desc"}, s)
    check("ui_state is validated", req("/api/settings", "POST", {"ui_state": {"filters": "nope"}})[0] == 400 and req("/api/settings", "POST", {"ui_state": {"scroll": -1}})[0] == 400)
    st, body, h = req("/api/export", raw=True)
    check("export downloads as a file", st == 200 and "attachment" in (h.get("Content-Disposition") or "") and json.loads(body)["process_match"].get("two"), h.get("Content-Disposition"))
    req("/api/settings", "POST", {"process_match": {"two": None}})
    st, r, _ = req("/api/import", "POST", {"doc": json.loads(body)})
    check("import over HTTP puts it back", st == 200 and r["ok"] and "two" in pm(), r)
    check("import rejects junk with 400", req("/api/import", "POST", {"doc": {"format": "x"}})[0] == 400)
    check("layout defaults: header top, sidebar left", req("/api/settings")[1]["settings"]["layout"] == {"header": "top", "sidebar": "left"})
    st, s, _ = req("/api/settings", "POST", {"layout": {"header": "bottom"}})
    check("layout: one bar can be set, the other keeps its default", s["settings"]["layout"] == {"header": "bottom", "sidebar": "left"}, s)
    check("layout rejects bad positions and unknown parts", all(req("/api/settings", "POST", {"layout": v})[0] == 400
          for v in ({"header": "middle"}, {"footer": "top"}, "top", {"sidebar": 3})))
    req("/api/settings", "POST", {"layout": {"header": "right", "sidebar": "top"}})
    doc2 = json.loads(req("/api/export", raw=True)[1])
    check("layout is part of the export", doc2["settings"]["layout"] == {"header": "right", "sidebar": "top"}, doc2["settings"].get("layout"))
    req("/api/settings", "POST", {"layout": {"header": "top", "sidebar": "left"}})
    req("/api/import", "POST", {"doc": doc2})
    check("body defaults: stacked, fit on, one-at-a-time off", req("/api/settings")[1]["settings"]["body"] == {"flow": "rows", "fit": True, "single": False})
    st, s, _ = req("/api/settings", "POST", {"body": {"flow": "columns", "single": True}})
    check("body: parts not sent keep their defaults", s["settings"]["body"] == {"flow": "columns", "fit": True, "single": True}, s)
    check("body rejects bad values and unknown parts", all(req("/api/settings", "POST", {"body": v})[0] == 400
          for v in ({"flow": "diagonal"}, {"fit": "yes"}, {"single": 1}, {"zoom": 2}, "rows")))
    req("/api/settings", "POST", {"body": {"flow": "columns", "fit": False, "single": True}})
    doc3 = json.loads(req("/api/export", raw=True)[1])
    req("/api/settings", "POST", {"body": {"flow": "rows", "fit": True, "single": False}})
    req("/api/import", "POST", {"doc": doc3})
    check("body arrangement is exported and comes back with an import", req("/api/settings")[1]["settings"]["body"] == {"flow": "columns", "fit": False, "single": True})
    check("layout comes back with an import", req("/api/settings")[1]["settings"]["layout"] == {"header": "right", "sidebar": "top"})
finally:
    srv.terminate(); srv.wait(5)

print("\nALL PASSED" if not fails else "\nFAILED: " + ", ".join(fails)); sys.exit(1 if fails else 0)
