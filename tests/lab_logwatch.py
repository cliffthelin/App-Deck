"""Real lab test for the per-app log watch: real journald writes via `logger`, a real text log, real processes."""
import json, os, shutil, stat, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

SERVER = str(Path(__file__).resolve().parent.parent / "server.py")
PORT = 18767
BASE = f"http://127.0.0.1:{PORT}"
lab = Path(tempfile.mkdtemp(prefix="launcher-logwatch-"))
apps, data = lab / "apps", lab / "data"
apps.mkdir(); data.mkdir()
lablog = lab / "lab.log"
lablog.write_text("old line labwatch ERROR from before the watch\n")      # must NOT be reported (before start)
detect_bin = lab / "labdetect-bin"
shutil.copy("/bin/bash", detect_bin)

watch_script = (
    f"logger -t labwatch -p user.warning 'labwatch: disk cache nearly full'; "
    f"logger -t labwatch -p user.err 'labwatch: failed to open config'; "
    f"logger -t unrelatedtool -p user.err 'unrelatedtool: something failed badly'; "
    f"echo 'labwatch WARNING: text log warning' >> {lablog}; sleep 300"
)
(apps / "labwatch.desktop").write_text(f"[Desktop Entry]\nType=Application\nName=Lab Watch\nExec=sh -c \"{watch_script}\"\n")
(apps / "labdetect.desktop").write_text(f"[Desktop Entry]\nType=Application\nName=Lab Detect\nExec={detect_bin} 300\n")

env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(apps), LAUNCHER_DATA_DIR=str(data))
srv = subprocess.Popen([sys.executable, "-I", SERVER], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
fails = []
ext = None


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def req(path, method="GET", body=None):
    h = {}
    data_b = None
    if method == "POST":
        h["Content-Type"] = "application/json"
        data_b = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=data_b, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def history(app_id):
    return req(f"/api/history?id={app_id}")[1]


try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)

    # ---- settings
    st, s = req("/api/settings")
    check("defaults served", s["settings"]["log_watch_seconds"] == 60 and s["settings"]["status_poll_seconds"] == 5, s)
    st, s = req("/api/settings", "POST", {"log_watch_seconds": 8, "log_files": [str(lablog)]})
    check("log settings saved", st == 200 and s["settings"]["log_watch_seconds"] == 8, s)
    st, s = req("/api/settings", "POST", {"process_match": {"labdetect": {"names": ["labdetect-bin"], "cmdline_contains": [], "untracked": False}}})
    st, s = req("/api/settings", "POST", {"status_poll_seconds": 7})
    check("saving one key keeps the others (no wipe)", s["settings"]["log_watch_seconds"] == 8 and "labdetect" in s["settings"]["process_match"], s)
    check("out-of-range rejected", req("/api/settings", "POST", {"log_watch_seconds": 99999})[0] == 400)
    check("bad type rejected", req("/api/settings", "POST", {"log_watch_seconds": "ten"})[0] == 400)
    check("unknown key rejected", req("/api/settings", "POST", {"nope": 1})[0] == 400)
    check("relative log path rejected", req("/api/settings", "POST", {"log_files": ["relative.log"]})[0] == 400)

    # ---- launch through the launcher: watch starts before the process
    t0 = time.time()
    st, r = req("/api/launch", "POST", {"id": "labwatch"})
    check("launch ok", st == 200 and r.get("ok"), r)
    time.sleep(1.5)
    h = history("labwatch")
    check("watch is active right after launch", h.get("watching") and h["watching"]["seconds"] == 8, h.get("watching"))
    time.sleep(10)
    h = history("labwatch")
    recs = h["records"]
    entries = [x for x in recs if x["type"] == "entry"]
    msgs = [(e["level"], e["message"]) for e in entries]
    check("session_start written", any(x["type"] == "session_start" and x["trigger"] == "launch" for x in recs))
    check("journal WARNING captured", ("warning", "labwatch: disk cache nearly full") in msgs, msgs)
    check("journal ERR captured", ("error", "labwatch: failed to open config") in msgs, msgs)
    check("unrelated app's error NOT captured", not any("unrelatedtool" in m for _, m in msgs), msgs)
    check("text-log warning captured", any(e["source"] == "lab.log" and e["level"] == "warning" for e in entries), entries)
    check("pre-existing text-log line NOT captured", not any("before the watch" in m for _, m in msgs), msgs)
    ends = [x for x in recs if x["type"] == "session_end"]
    check("session_end with counts", ends and ends[-1]["errors"] == 1 and ends[-1]["warnings"] == 2, ends)
    check("watch finished", h.get("watching") is None)
    check("no duplicates (journal + syslog copy)", len(set(m for _, m in msgs)) == len(msgs), msgs)
    hist = data / "applications" / "labwatch" / "history.jsonl"
    check("history file at applications/<id>/history.jsonl", hist.exists())
    check("history file is private (0600), folder 0700",
          stat.S_IMODE(hist.stat().st_mode) == 0o600 and stat.S_IMODE(hist.parent.stat().st_mode) == 0o700)
    sm = req("/api/history-summary")[1]["summaries"].get("labwatch", {})
    check("summary for badges", sm.get("errors") == 1 and sm.get("warnings") == 2, sm)
    req("/api/stop", "POST", {"id": "labwatch"})

    # ---- disabled (0 seconds): no new session
    before = len([x for x in history("labwatch")["records"] if x["type"] == "session_start"])
    req("/api/settings", "POST", {"log_watch_seconds": 0})
    req("/api/launch", "POST", {"id": "labwatch"}); time.sleep(1.5)
    after = len([x for x in history("labwatch")["records"] if x["type"] == "session_start"])
    check("0 seconds disables the watch", after == before, (before, after))
    req("/api/stop", "POST", {"id": "labwatch"})

    # ---- detected: app turns on outside the launcher
    req("/api/settings", "POST", {"log_watch_seconds": 4})
    req("/api/status")                                      # baseline snapshot: nothing running
    ext = subprocess.Popen([str(detect_bin), "-c", "sleep 300; true"], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    on = False
    for _ in range(20):
        time.sleep(0.5)
        if any(a["id"] == "labdetect" and a["running"] for a in req("/api/status")[1]["apps"]):
            on = True; break
    check("externally started app shows running (by name)", on)
    time.sleep(1)
    starts = [x for x in history("labdetect")["records"] if x["type"] == "session_start"]
    check("watch started with trigger 'detected'", starts and starts[-1]["trigger"] == "detected", starts)
    time.sleep(5)
    check("detected watch finished", history("labdetect").get("watching") is None)
finally:
    for _id in ('labwatch',):
        try: req('/api/stop', 'POST', {'id': _id})
        except Exception: pass
    if ext:
        import signal
        try: os.killpg(ext.pid, signal.SIGTERM)       # the whole group, so no child outlives the test
        except OSError: pass
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
    try:
        out = srv.stdout.read().decode(errors="replace")
        print("--- server output (tail) ---")
        print("\n".join(out.splitlines()[-25:]))
    except Exception as exc:
        print("could not read server output", exc)
    left = subprocess.run(["pgrep", "-f", f"sleep 300"], capture_output=True, text=True).stdout.split()
    print("leftover 'sleep 300' pids (lab leak check; may include unrelated):", left or "none")

print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
