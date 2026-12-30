"""Real read-only test of update checks. Never applies an update (no confirm on any app that has an update command)."""
import json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

SERVER = str(Path(__file__).resolve().parent.parent / "server.py")
PORT = 18773
BASE = f"http://127.0.0.1:{PORT}"
data = Path(tempfile.mkdtemp(prefix="launcher-updates-"))
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_DATA_DIR=str(data))
srv = subprocess.Popen([sys.executable, "-I", SERVER], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:200]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def req(path, method="GET", body=None):
    h, d = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)
    apps = {a["id"]: a for a in req("/api/apps")[1]["apps"]}

    t0 = time.time()
    st, r = req("/api/check-updates", "POST", {})
    took = time.time() - t0
    res = r["results"]
    check("check-all returns an entry per existing app", st == 200 and len(res) >= 100, len(res))
    check("check-all finished in a sane time", took < 90, f"{took:.0f}s")
    sources = {e["source"] for e in res.values()}
    check("origins detected across kinds", {"snap", "deb", "manual"} <= sources, sources)
    keys = {"ok", "error", "cmd", "source", "package", "installed", "available", "update_available", "checked_at"}
    check("entries have the expected shape", all(keys <= set(e) for e in res.values()))
    check("update_available is true/false/None only", all(e["update_available"] in (True, False, None) for e in res.values()))
    check("pending updates carry a command (copy-paste)", all(e["cmd"] for e in res.values() if e["update_available"]))
    check("manual apps are 'unknown', not accused", all(e["update_available"] is None and e["cmd"] is None for e in res.values() if e["source"] == "manual"))
    check("deb entries say how old apt's lists are", all(e.get("lists_age_seconds") is not None for e in res.values() if e["source"] == "deb"))

    st, up = req("/api/updates")
    check("GET /api/updates serves stored state + meta", st == 200 and "last_full_check" in up["meta"] and len(up["updates"]) >= 100, up["meta"])

    snap_app = next((i for i, e in res.items() if e["source"] == "snap"), None)
    if snap_app:
        st, e = req("/api/update", "POST", {"id": snap_app})
        check("/api/update without confirm is a read-only check", st == 200 and "update_available" in e and "output" in e and not e.get("output"), e)

    manual = next(i for i, e in res.items() if e["source"] == "manual")
    st, r2 = req("/api/update", "POST", {"id": manual, "confirm": True})
    check("confirm on an app with no update command does nothing", r2.get("ok") is False and r2.get("cmd") is None, r2)
    import sqlite3
    _c = sqlite3.connect(data / "launcher.sqlite")
    state = [json.loads(r[0]) for r in _c.execute("select data from update_state")]
    _c.close()
    check("nothing was ever applied (no last_apply anywhere)", state and not any("last_apply" in v for v in state))

    check("update_scan accepts daily", req("/api/settings", "POST", {"update_scan": "daily"})[0] == 200)
    check("update_scan rejects hourly", req("/api/settings", "POST", {"update_scan": "hourly"})[0] == 400)

    # the scheduler: an overdue 'daily' check must run by itself (first look is 60 s after start)
    def _meta(value=None):
        c = sqlite3.connect(data / "launcher.sqlite", timeout=10)
        try:
            if value is not None:
                c.execute("insert or replace into meta (key, value) values ('last_full_check', ?)", (json.dumps(value),)); c.commit()
            row = c.execute("select value from meta where key = 'last_full_check'").fetchone()
            return json.loads(row[0]) if row else 0
        finally:
            c.close()
    _meta(time.time() - 3 * 86400)
    deadline = time.time() + 120
    ran = False
    while time.time() < deadline:
        time.sleep(5)
        last = _meta()
        if time.time() - last < 100:
            ran = True; break
    check("scheduler runs an overdue daily check by itself", ran)
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
