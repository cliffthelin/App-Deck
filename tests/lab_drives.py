"""Real lab test: drive grouping + missing detection through the HTTP API (isolated server, throwaway entries)."""
import getpass, json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

SERVER = str(Path(__file__).resolve().parent.parent / "server.py")
PORT = 18771
BASE = f"http://127.0.0.1:{PORT}"
lab = Path(tempfile.mkdtemp(prefix="launcher-drives-"))
apps, data = lab / "apps", lab / "data"
apps.mkdir(); data.mkdir()
real = lab / "real.sh"; real.write_text("#!/bin/sh\nexit 0\n"); real.chmod(0o755)


# This user's removable-drive folder, and one drive that is really mounted there (if any), so the test runs on any machine.
USER_MEDIA = f"/run/media/{getpass.getuser()}"
MOUNTED = next((p for p in sorted(Path(USER_MEDIA).glob("*")) if p.is_dir() and p.is_mount()), None) if Path(USER_MEDIA).is_dir() else None


def entry(name, exec_line, extra=""):
    (apps / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name}\nExec={exec_line}\n{extra}")


entry("labok", f"env FOO=1 bash {real} %U")
entry("labnodrive", f"{USER_MEDIA}/NO_SUCH_DRIVE_TEST/x.sh")
entry("labotheruser", "/run/media/someoneelse/THEIRDISK/run.sh")
entry("labgone", f"{lab}/gone.sh")
entry("labcmd", "definitely-not-a-command-xyz")
entry("labtry", "/bin/true", "TryExec=/nonexistent/thing\n")
entry("labinline", "sh -c 'sleep 1'")
if MOUNTED is not None:
    entry("labmounted", f"{MOUNTED}/__no_such_file_lab_test__.sh")
snap_bin = next((p for p in sorted(Path("/snap/bin").glob("*")) if p.exists()), None) if Path("/snap/bin").is_dir() else None
has_snap = snap_bin is not None
if has_snap:
    entry("labsnap", f"{snap_bin} %u")

env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(apps), LAUNCHER_DATA_DIR=str(data))
srv = subprocess.Popen([sys.executable, "-I", SERVER], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def req(path, method="GET", body=None):
    h, d = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def findmnt(path):
    out = subprocess.run(["findmnt", "-n", "-o", "TARGET,FSTYPE", "-T", str(path)], capture_output=True, text=True).stdout.split()
    return out[0], out[1]


try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)
    st, j = req("/api/apps")
    by = {a["id"]: a for a in j["apps"]}
    expect_target, expect_fs = findmnt(lab)
    expect_id = "/" if expect_fs in ("tmpfs", "overlay") else expect_target

    a = by["labok"]
    check("wrapper skipped: target is real.sh", a["target"] == str(real) and a["exists"] is True, a.get("target"))
    check("existing target -> drive of its filesystem", a["drive"]["id"] == expect_id and a["drive"]["mounted"], (a["drive"], expect_id))

    a = by["labnodrive"]
    check("offline drive detected", a["exists"] is False and a["missing_reason"] == "drive_offline", a)
    check("offline drive label from path", a["drive"]["label"] == "NO_SUCH_DRIVE_TEST" and a["drive"]["mounted"] is False, a["drive"])
    a = by["labotheruser"]
    check("other user's removable mount flagged offline with owner", a["missing_reason"] == "drive_offline" and a["drive"].get("owner") == "someoneelse", a["drive"])

    a = by["labgone"]
    check("missing file on mounted fs -> file_missing", a["exists"] is False and a["missing_reason"] == "file_missing" and a["drive"]["id"] == expect_id, a)
    a = by["labcmd"]
    check("bare unknown command -> command_not_found", a["missing_reason"] == "command_not_found", a)
    a = by["labtry"]
    check("TryExec missing -> missing", a["exists"] is False, a)
    a = by["labinline"]
    check("inline sh -c script is not accused", a["exists"] is True and a["target_kind"] == "inline", a)
    if MOUNTED is not None:
        a = by["labmounted"]
        check("missing file on a mounted drive -> file_missing, that drive", a["missing_reason"] == "file_missing" and a["drive"]["label"] == MOUNTED.name and a["drive"]["mounted"], a["drive"])
    if has_snap:
        a = by["labsnap"]
        check("snap app lands on System drive, not a loop device", a["exists"] and a["drive"]["label"] == "System drive", a["drive"])

    drives = {d["id"]: d for d in j["drives"]}
    check("drives summary: system first", j["drives"][0]["id"] == "/", [d["id"] for d in j["drives"]])
    check("drives summary counts missing", drives[f"{USER_MEDIA}/NO_SUCH_DRIVE_TEST"]["missing_count"] == 1 and drives[f"{USER_MEDIA}/NO_SUCH_DRIVE_TEST"]["app_count"] == 0)
    check("offline drives sort after mounted ones", [d["mounted"] for d in j["drives"]] == sorted([d["mounted"] for d in j["drives"]], reverse=True))

    st, r = req("/api/launch", "POST", {"id": "labgone"})
    check("launching a missing app is refused (409)", st == 409 and "target missing" in r.get("error", ""), (st, r))
    st, r = req("/api/launch", "POST", {"id": "labnodrive"})
    check("offline-drive app refused, says why", st == 409 and "drive offline" in r.get("error", ""), (st, r))

    (lab / "gone.sh").write_text("#!/bin/sh\n")           # the file comes back
    st, j2 = req("/api/rescan", "POST", {})
    by2 = {a["id"]: a for a in j2["apps"]}
    check("rescan picks up the restored file", st == 200 and by2["labgone"]["exists"] is True, by2["labgone"])
    check("GET /api/rescan not allowed (POST only)", req("/api/rescan")[0] == 404)
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
