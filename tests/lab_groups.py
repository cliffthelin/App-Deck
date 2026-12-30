"""Real test of groups (groups.py): create / rename / delete / move, persistence, and the HTTP endpoints.
Throwaway data dir and throwaway .desktop files only."""
import json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import db, groups  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:200]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def refused(fn, *a, **k):
    try:
        fn(*a, **k)
        return None
    except groups.GroupError as e:
        return str(e)


apps = [{"id": "player1", "category": "Video"}, {"id": "player2", "category": "Video"}, {"id": "painter1", "category": "Graphics"},
        {"id": "calc", "category": "Utility"}, {"id": "misc", "category": "Other"}]
d = Path(tempfile.mkdtemp(prefix="launcher-groups-"))
s = db.get(d)
snap = lambda: {g["name"]: g["count"] for g in groups.listing(apps, groups.read_state(s))}
cats = lambda: {a["id"]: a["category"] for a in groups.apply(apps, groups.read_state(s))}

check("starts as the apps' own categories", snap() == {"Graphics": 1, "Other": 1, "Utility": 1, "Video": 2}, snap())
# ---- create
groups.create(s, apps, "Work tools")
check("a new group exists even while empty", snap().get("Work tools") == 0, snap())
check("duplicate (ignoring case) refused", "already" in (refused(groups.create, s, apps, "work TOOLS") or ""))
check("duplicate of a built-in category refused", "already" in (refused(groups.create, s, apps, "video") or ""))
check("empty / too long / control characters refused", all(refused(groups.create, s, apps, n) for n in ("", "   ", "x" * 41, "bad\x07name", "@all")))
check("the page's own entries can't be used as names", all(refused(groups.create, s, apps, n) for n in ("All", "services", "Top Used", "Missing")))
# ---- move
groups.move(s, apps, "calc", "Work tools")
check("move an app into a group", cats()["calc"] == "Work tools" and snap()["Work tools"] == 1 and snap().get("Utility") is None, snap())
check("moving to a group that doesn't exist is refused", "doesn't exist" in (refused(groups.move, s, apps, "calc", "Nope") or ""))
check("...unless asked to create it", groups.move(s, apps, "painter1", "Art", create_missing=True)["group"] == "Art" and cats()["painter1"] == "Art")
check("group name matched ignoring case, canonical spelling kept", groups.move(s, apps, "player2", "work TOOLS")["group"] == "Work tools")
check("moving back to where it belongs clears the override", groups.move(s, apps, "player2", "Video")["group"] == "Video" and "player2" not in groups.read_state(s)["overrides"])
check("unknown app refused", "unknown" in (refused(groups.move, s, apps, "ghost", "Video") or ""))
groups.move(s, apps, "calc", None)
check("'automatic' puts the app back in its original category", cats()["calc"] == "Utility")
groups.move(s, apps, "calc", "Work tools")
# ---- rename (custom group, and a built-in category)
groups.rename(s, apps, "Work tools", "Office stuff")
check("renaming a custom group moves its apps with it", cats()["calc"] == "Office stuff" and "Work tools" not in snap(), snap())
groups.rename(s, apps, "Video", "Movies")
check("renaming a built-in category renames it for its apps", cats()["player1"] == "Movies" and cats()["player2"] == "Movies" and "Video" not in snap(), snap())
check("...remembered as an alias, so later apps in that category follow too",
      groups.apply([{"id": "newapp", "category": "Video"}], groups.read_state(s))[0]["category"] == "Movies")
check("rename onto an existing name refused", "already" in (refused(groups.rename, s, apps, "Movies", "art") or ""))
check("rename of a group that doesn't exist refused", "doesn't exist" in (refused(groups.rename, s, apps, "Nope", "X") or ""))
groups.rename(s, apps, "Movies", "Video")
check("renaming back to the original name drops the alias", groups.read_state(s)["aliases"] == {} and cats()["player1"] == "Video")
groups.rename(s, apps, "Video", "video")
check("a case-only rename is allowed", cats()["player1"] == "video")
groups.rename(s, apps, "video", "Video")
# ---- delete
groups.move(s, apps, "painter1", "Office stuff")
r = groups.delete(s, apps, "Office stuff")
check("deleting a group sends moved-in apps back where they came from", cats()["painter1"] == "Graphics" and cats()["calc"] == "Utility" and r["moved_back"] == 2, (cats(), r))
check("the deleted group is gone", "Office stuff" not in snap())
r = groups.delete(s, apps, "Video")
check("deleting a built-in category files its own apps under Other", cats()["player1"] == "Other" and cats()["player2"] == "Other" and "Video" not in snap(), (cats(), snap()))
check("Other can't be deleted", "stays" in (refused(groups.delete, s, apps, "Other") or ""))
check("deleting a group that doesn't exist is refused", "doesn't exist" in (refused(groups.delete, s, apps, "Nope") or ""))
check("no app was ever lost", sorted(cats()) == sorted(a["id"] for a in apps) and sum(snap().values()) == len(apps), snap())
# ---- persistence across a restart (a fresh Store on the same file)
groups.create(s, apps, "Keep me"); groups.move(s, apps, "misc", "Keep me")
db._stores.clear()
s2 = db.get(d)
check("everything survives a restart", groups.apply(apps, groups.read_state(s2))[4]["category"] == "Keep me" and "Keep me" in [g["name"] for g in groups.listing(apps, groups.read_state(s2))])

# ---- over HTTP, with real .desktop files
lab = Path(tempfile.mkdtemp(prefix="launcher-groups-http-"))
(lab / "apps").mkdir(); (lab / "data").mkdir()
for n, cat in (("labone", "Video"), ("labtwo", "Video"), ("labthree", "Graphics")):
    (lab / "apps" / f"{n}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={n}\nExec=/bin/true\nCategories={cat};\n")
PORT = 18779
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(lab / "apps"), LAUNCHER_DATA_DIR=str(lab / "data"))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def req(path, method="GET", body=None):
    h, dd = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; dd = json.dumps(body or {}).encode()
    r = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=dd, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)
    cat_of = lambda: {a["id"]: a["category"] for a in req("/api/apps")[1]["apps"]}
    check("/api/apps shows the original categories", cat_of() == {"labone": "Video", "labtwo": "Video", "labthree": "Graphics"}, cat_of())
    st, r = req("/api/groups", "POST", {"action": "create", "name": "Favourites"})
    check("create over HTTP", st == 200 and any(g["name"] == "Favourites" and g["count"] == 0 for g in r["groups"]), r)
    st, r = req("/api/groups", "POST", {"action": "move", "app_id": "labone", "group": "Favourites"})
    check("move over HTTP is reflected in /api/apps", st == 200 and cat_of()["labone"] == "Favourites" and req("/api/apps")[1]["apps"][0].get("original_category") in ("Video", "Graphics"), r)
    st, r = req("/api/groups", "POST", {"action": "rename", "name": "Favourites", "new_name": "Top picks"})
    check("rename over HTTP", st == 200 and cat_of()["labone"] == "Top picks", r)
    st, r = req("/api/groups", "POST", {"action": "delete", "name": "Top picks"})
    check("delete over HTTP puts the app back", st == 200 and cat_of()["labone"] == "Video", r)
    check("a refused operation is a 400 with a reason", req("/api/groups", "POST", {"action": "create", "name": "All"})[0] == 400)
    check("unknown action is a 400", req("/api/groups", "POST", {"action": "explode"})[0] == 400)
    check("GET /api/groups lists groups", req("/api/groups")[0] == 200 and {g["name"] for g in req("/api/groups")[1]["groups"]} >= {"Video", "Graphics"})
    req("/api/groups", "POST", {"action": "move", "app_id": "labtwo", "group": "Mine", "create": True})
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
# a restart of the server keeps the arrangement
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)
    check("the arrangement survives a server restart", cat_of()["labtwo"] == "Mine", cat_of())
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()

print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
