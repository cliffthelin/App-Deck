"""Real test of process recognition and stopping (procs.py + /api/stop + /api/status).
Every process it signals is one it started itself (renamed copies of bash, own process groups); nothing else is touched."""
import json, os, shutil, signal, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import procs  # noqa: E402

SELF_TOKEN = "labprocs-selftest-token"
PORT = 18778
BASE = f"http://127.0.0.1:{PORT}"
lab = Path(tempfile.mkdtemp(prefix="launcher-procs-"))
apps, data = lab / "apps", lab / "data"
apps.mkdir(); data.mkdir()
fails = []
children = []          # (Popen) everything we start, killed as groups at the end


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:200]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def bin_copy(name):
    dst = lab / name
    if not dst.exists():
        shutil.copy("/bin/bash", dst)
    return dst


def spawn(argv):
    p = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    children.append(p)
    return p


def alive(p):
    return p.poll() is None


def wait_dead(p, seconds=5):
    for _ in range(int(seconds * 10)):
        if not alive(p):
            return True
        time.sleep(0.1)
    return False


# ------------------------------------------------------------------ module level: matching rules
import atexit
def _cleanup():
    for c in children:
        try:
            os.killpg(c.pid, signal.SIGKILL)       # each child leads its own process group
        except OSError:
            pass


atexit.register(_cleanup)
unique = bin_copy("labuniq-bin")
script = lab / "labscript-run.sh"; script.write_text("#!/bin/bash\nsleep 300\ntrue\n"); script.chmod(0o755)

check("generic program -> untracked, with a reason", procs.default_match_spec({"id": "g", "name": "G", "exec": "sleep 300"})["untracked"] is True
      and "generic" in procs.default_match_spec({"id": "g", "name": "G", "exec": "sleep 300"})["reason"])
check("an interpreter's script is followed, not the interpreter", procs.default_match_spec({"id": "p", "name": "P", "exec": "python3 /opt/app/main.py --x"})["names"] == ["main.py"])
check("snap app is matched by its snap name", procs.default_match_spec({"id": "f", "name": "F", "exec": "env X=1 /snap/bin/exampleapp %u"})["names"] == ["exampleapp"])
check("flatpak is matched by its app id", procs.default_match_spec({"id": "b", "name": "B", "exec": "flatpak run --branch=stable com.example.App @@u %U @@"})["cmdline_contains"] == ["com.example.App"])
check("an inline shell command is not guessed at", procs.default_match_spec({"id": "i", "name": "I", "exec": 'bash -c "source ~/.profile; cd /x && uv run y"'})["untracked"] is True)

a = spawn([str(unique), "-c", "sleep 300; true"])
decoy = spawn(["bash", "-c", "sleep 300; true", "labuniq-bin"])         # only mentions the name as an argument
b = spawn(["bash", str(script)])
time.sleep(0.6)
scan = procs.proc_scan()
hit = {p["pid"] for p in procs.match_pids({"names": ["labuniq-bin"], "cmdline_contains": [], "untracked": False}, scan)}
check("matches a process by its own program name", a.pid in hit, hit)
check("does NOT match a process that merely has the name as an argument", decoy.pid not in hit, hit)
check("matches a script run through an interpreter", b.pid in {p["pid"] for p in procs.match_pids({"names": ["labscript-run.sh"], "cmdline_contains": [], "untracked": False}, scan)})
check("a generic name never matches anything", procs.match_pids({"names": ["bash", "sleep", "python3"], "cmdline_contains": [], "untracked": False}, scan) == [])
check("an untracked app never matches", procs.match_pids({"names": ["labuniq-bin"], "cmdline_contains": [], "untracked": True}, scan) == [])

# ------------------------------------------------------------------ safety rules of stop_matching
check("untracked apps cannot be stopped", procs.stop_matching({"names": ["labuniq-bin"], "untracked": True})["ok"] is False and alive(a))
check("a protected program's name matches nothing, so nothing is signalled",
      procs.stop_matching({"names": ["gnome-shell", "systemd", "Xorg"], "cmdline_contains": [], "untracked": False})["signalled"] == [])
me = procs.stop_matching({"names": [], "cmdline_contains": [SELF_TOKEN], "untracked": False})
check("refuses to signal this very process (the launcher itself)", me["ok"] is False and "launcher" in me["error"], me)
many = [spawn([str(bin_copy("labmany-bin")), "-c", "sleep 60; true"]) for _ in range(procs.MAX_MATCHED_PIDS + 3)]
time.sleep(1.0)
res = procs.stop_matching({"names": ["labmany-bin"], "cmdline_contains": [], "untracked": False})
check("a name matching far too many processes is refused", res["ok"] is False and "too many" in res["error"] and all(alive(c) for c in many), res)
for c in many:
    os.killpg(c.pid, signal.SIGKILL)
stubborn = spawn([str(bin_copy("labstub-bin")), "-c", "trap '' TERM; sleep 300; true"])
time.sleep(0.6)
r1 = procs.stop_matching({"names": ["labstub-bin"], "cmdline_contains": [], "untracked": False})
check("SIGTERM that is ignored is reported honestly (still running)", r1["ok"] and not r1["stopped"] and alive(stubborn), r1)
r2 = procs.stop_matching({"names": ["labstub-bin"], "cmdline_contains": [], "untracked": False}, force=True)
check("an explicit force stops it", r2["stopped"] and wait_dead(stubborn), r2)

# ------------------------------------------------------------------ end to end over HTTP
(apps / "labgeneric.desktop").write_text("[Desktop Entry]\nType=Application\nName=Lab Generic\nExec=sleep 300\n")
(apps / "labuniq.desktop").write_text(f"[Desktop Entry]\nType=Application\nName=Lab Unique\nExec={unique} -c 'sleep 300; true'\n")
(apps / "labscript.desktop").write_text(f"[Desktop Entry]\nType=Application\nName=Lab Script\nExec=bash {script}\n")
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(apps), LAUNCHER_DATA_DIR=str(data))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def req(path, method="GET", body=None):
    h, d = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def running_ids():
    return {x["id"] for x in req("/api/status")[1]["apps"] if x["running"]}


try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)
    req("/api/settings", "POST", {"log_watch_seconds": 0})
    # no label for the earlier processes: kill the ones from the module-level part so the server sees a clean slate
    for c in (a, decoy, b):
        os.killpg(c.pid, signal.SIGKILL)
    time.sleep(0.5)

    generic = spawn(["sleep", "300"])
    time.sleep(0.5)
    check("a generic-name app is not reported running (no guessing)", "labgeneric" not in running_ids())
    info = req("/api/info?id=labgeneric&kind=app")[1]
    check("the page is told why: tracking is untracked, with a reason", info["tracking"]["untracked"] is True and info["tracking"]["reason"], info.get("tracking"))
    st, r = req("/api/stop", "POST", {"id": "labgeneric"})
    check("stopping an untracked app is refused and the process lives", r.get("ok") is False and "Settings" in r.get("error", "") and alive(generic), r)

    ext = spawn([str(unique), "-c", "sleep 300; true"])      # started OUTSIDE the launcher
    time.sleep(0.8)
    check("an app started outside the launcher is seen running", "labuniq" in running_ids())
    st, r = req("/api/stop", "POST", {"id": "labuniq"})
    check("...and the launcher can stop it", st == 200 and r.get("ok") and r.get("stopped") and wait_dead(ext), r)
    time.sleep(0.5)
    check("...after which it shows as not running", "labuniq" not in running_ids())

    ext2 = spawn(["bash", str(script)])
    time.sleep(0.8)
    check("a script app started elsewhere is seen running", "labscript" in running_ids())
    st, r = req("/api/stop", "POST", {"id": "labscript"})
    check("...and stopped by name", r.get("stopped") is True and wait_dead(ext2), r)
    st, r = req("/api/stop", "POST", {"id": "labuniq"})
    check("stopping an app that is not running is a harmless no", st == 200 and r.get("ok") and r.get("stopped"), r)
    check("an unknown app is refused", req("/api/stop", "POST", {"id": "nope"})[0] == 404)
    check("the generic 'sleep' we started is still alive (nothing else was touched)", alive(generic))
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
    for c in children:
        try:
            os.killpg(c.pid, signal.SIGKILL)
        except OSError:
            pass

print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
