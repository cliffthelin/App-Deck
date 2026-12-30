"""Real test of the launch log + frequent list: SQLite module checks, then end-to-end over HTTP.
Starts its own server on a private port with a throwaway data dir; starts/stops only processes it created."""
import json, os, shutil, signal, sqlite3, stat, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import usage  # noqa: E402

PORT = 18777
BASE = f"http://127.0.0.1:{PORT}"
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:200]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


# ------------------------------------------------------------------ module level
d = Path(tempfile.mkdtemp(prefix="launcher-usage-"))
now = time.time()
check("first open recorded", usage.record(d, "appone", "app", "launch", now - 3 * 86400))
check("duplicate within 60s ignored", not usage.record(d, "appone", "app", "detected", now - 3 * 86400 + 30))
for i in range(1, 5):
    usage.record(d, "appone", "app", "launch", now - 3 * 86400 + i * 3600)
for i in range(3):
    usage.record(d, "apptwo", "app", "launch", now - 2 * 86400 + i * 3600)
for i in range(10):
    usage.record(d, "oldapp", "app", "launch", now - 300 * 86400 + i * 3600)
usage.record(d, "gone", "app", "launch", now - 86400)
known = {"appone": "app", "apptwo": "app", "oldapp": "app", "filesapp": "app", "webapp": "app", "cups.service": "service"}
items = usage.frequent(d, known, 10, gnome_path=Path("/nonexistent"), now=now)
check("ranked by recent opens, then all-time", [i["id"] for i in items] == ["appone", "apptwo", "oldapp"], [i["id"] for i in items])
check("apps that no longer exist are not shown", "gone" not in [i["id"] for i in items])
check("counts are right", {i["id"]: i["opens"] for i in items} == {"appone": 5, "apptwo": 3, "oldapp": 10}, items)
check("invalid input refused", not usage.record(d, "", "app", "launch") and not usage.record(d, "x", "weird", "launch"))
g = d / "application_state"
g.write_text('<?xml version="1.0"?><application-state><context id=""><application id="google-webapp.desktop" score="7477.4" last-seen="1"/>'
             '<application id="webapp.desktop" score="900" last-seen="1"/><application id="filesapp.desktop" score="1325.9" last-seen="1"/>'
             '<application id="apptwo.desktop" score="5000" last-seen="1"/><application id="zero.desktop" score="0" last-seen="1"/></context></application-state>')
items = usage.frequent(d, known, 10, gnome_path=g, now=now)
ids = [(i["id"], i["source"]) for i in items]
check("gnome seed fills the rest, launcher history first", ids[:3] == [("appone", "launcher"), ("apptwo", "launcher"), ("oldapp", "launcher")] and ("filesapp", "gnome") in ids and ("webapp", "gnome") in ids, ids)
check("seed never duplicates a launcher entry", [i for i, _ in ids].count("apptwo") == 1)
check("limit respected", len(usage.frequent(d, known, 2, gnome_path=g, now=now)) == 2)
check("corrupt gnome file is ignored", len(usage.frequent(d, known, 10, gnome_path=Path(__file__), now=now)) == 3)
check("database file is private (0600)", stat.S_IMODE(os.stat(d / "launcher.sqlite").st_mode) == 0o600)
con = sqlite3.connect(d / "launcher.sqlite")
check("summary table matches the events", dict(con.execute("select app_id, opens from launch_summary")) == {"appone": 5, "apptwo": 3, "oldapp": 10, "gone": 1})
check("events and summary agree on the totals", con.execute("select count(*) from launch_events").fetchone()[0] == 19)
con.close()

# ------------------------------------------------------------------ end to end
lab = Path(tempfile.mkdtemp(prefix="launcher-usage-http-"))
apps, data = lab / "apps", lab / "data"
apps.mkdir(); data.mkdir()
(lab / "sleeper").write_text("#!/bin/sh\nexec sleep 300\n"); (lab / "sleeper").chmod(0o755)
(apps / "labfreq.desktop").write_text(f"[Desktop Entry]\nType=Application\nName=Lab Freq\nExec={lab}/sleeper\n")
detect_bin = lab / "labfreqdetect-bin"
shutil.copy("/bin/bash", detect_bin)
(apps / "labdetect.desktop").write_text(f"[Desktop Entry]\nType=Application\nName=Lab Detect\nExec={detect_bin} -c 'sleep 300; true'\n")
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(apps), LAUNCHER_DATA_DIR=str(data))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
ext = None


def req(path, method="GET", body=None):
    h, dd = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; dd = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=dd, method=method, headers=h)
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
    req("/api/settings", "POST", {"log_watch_seconds": 0, "process_match": {"labdetect": {"names": ["labfreqdetect-bin"], "cmdline_contains": [], "untracked": False}}})
    st, j = req("/api/frequent")
    check("empty at first (no history, and GNOME seed names no lab apps)", st == 200 and j["items"] == [], j)
    st, r = req("/api/launch", "POST", {"id": "labfreq"})
    check("launch ok", st == 200 and r.get("ok"), r)
    items = req("/api/frequent")[1]["items"]
    check("launched app appears with 1 open from the launcher", items and items[0]["id"] == "labfreq" and items[0]["opens"] == 1 and items[0]["source"] == "launcher", items)
    req("/api/stop", "POST", {"id": "labfreq"})
    req("/api/launch", "POST", {"id": "labfreq"})
    check("a quick relaunch is not counted twice", req("/api/frequent")[1]["items"][0]["opens"] == 1)
    req("/api/stop", "POST", {"id": "labfreq"})
    check("unknown limit rejected", req("/api/frequent?limit=abc")[0] == 400)
    check("the launch log is in the one database in the data dir", (data / "launcher.sqlite").exists() and not (data / "usage.sqlite").exists())

    req("/api/status")                                           # baseline: nothing running outside the launcher
    ext = subprocess.Popen([str(detect_bin), "-c", "sleep 300; true"], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    seen = False
    for _ in range(20):
        time.sleep(0.5)
        if any(a["id"] == "labdetect" for a in req("/api/status")[1]["apps"]):
            seen = True; break
    check("an app started outside the launcher is noticed", seen)
    items = {i["id"]: i for i in req("/api/frequent")[1]["items"]}
    check("...and counted as an open", "labdetect" in items and items["labdetect"]["opens"] == 1, items)
finally:
    try:
        req("/api/stop", "POST", {"id": "labfreq"})
    except Exception:
        pass
    if ext:
        try:
            os.killpg(ext.pid, signal.SIGTERM)
        except OSError:
            pass
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()

print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
