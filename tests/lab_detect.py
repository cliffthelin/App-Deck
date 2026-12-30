"""Real test of detect.py: the shape of the report, the freedesktop folder order, that the report is private (no home folder, user or
host name), the unwritable-data-folder and busy-port cases, and /api/detect with its "needs judgment" section.
Throwaway folders and desktop entries only; every probe is read-only."""
import getpass, json, os, socket, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

lab = Path(tempfile.mkdtemp(prefix="launcher-detect-"))
share1, share2, home_share = lab / "share1", lab / "share2", lab / "home-share"
for d in (share1, share2, home_share):
    (d / "applications").mkdir(parents=True)
# The freedesktop folders are chosen by these two variables, so set them before scan/detect read them.
os.environ["XDG_DATA_DIRS"] = f"{share1}:{share2}"
os.environ["XDG_DATA_HOME"] = str(home_share)
import detect, scan  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:220]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def entry(folder, name, display, cats):
    (folder / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={display}\nComment=Lab {display}\nExec=/bin/true\nCategories={cats}\n")


# ---- the folder rule
dirs = scan.default_app_dirs()
pos = {d: i for i, d in enumerate(dirs)}
mine = [share2 / "applications", share1 / "applications", home_share / "applications"]
check("the freedesktop rule: the first-listed data folder has the highest priority, the user's folder is last",
      all(m in pos for m in mine) and pos[mine[0]] < pos[mine[1]] < pos[mine[2]] and dirs[-1] == mine[2], [str(d) for d in dirs])
check("no folder is listed twice", len(dirs) == len(set(dirs)))
check("the Snap and Flatpak export folders are included", any("snapd" in str(d) for d in dirs) and any("flatpak" in str(d) for d in dirs), [str(d) for d in dirs])

entry(share1 / "applications", "one", "One", "Utility;")
entry(share2 / "applications", "two", "Two", "Utility;")
rep = detect.run(scanned_dirs=dirs, data_dir=lab / "data", port=1)
ids = [c["id"] for c in rep["checks"]]
check("every probe reports once", len(ids) == len(set(ids)) and {"python", "system", "desktop_entries", "package_sources", "services", "journal", "processes",
      "mounts", "icons", "data_dir", "model_servers", "claude_cli", "port"} <= set(ids), ids)
check("every check has the same shape", all(set(c) == {"id", "title", "status", "detail", "fix"} and c["status"] in ("ok", "info", "warn", "missing") for c in rep["checks"]))
check("the summary counts match the checks", sum(rep["summary"].values()) == len(rep["checks"]) and all(rep["summary"][k] == sum(1 for c in rep["checks"] if c["status"] == k) for k in rep["summary"]))
by = {c["id"]: c for c in rep["checks"]}
check("python is judged against the minimum", by["python"]["status"] == "ok" and "Python 3." in by["python"]["detail"], by["python"])
check("entries in every named folder are counted", "share1/applications: 1 entries" in by["desktop_entries"]["detail"].replace(str(lab) + "/", "")
      and "share2/applications: 1 entries" in by["desktop_entries"]["detail"].replace(str(lab) + "/", ""), by["desktop_entries"]["detail"])
check("with every folder scanned there is no 'not read' warning", "NOT read" not in by["desktop_entries"]["detail"], by["desktop_entries"]["detail"])

only = detect.check_desktop_entries([share1 / "applications"])
check("a folder with apps that the launcher does not read is flagged", only["status"] == "warn" and "NOT read by the launcher" in only["detail"] and "LAUNCHER_APP_DIRS" in only["fix"], only)

# ---- privacy of the report
text = detect.to_text(rep) + json.dumps(rep)
secrets = {"home folder": str(Path.home()), "user name": getpass.getuser(), "host name": socket.gethostname()}
for label, value in secrets.items():
    if value and len(value) >= 3:
        # a short user name can be an ordinary word; look for it as a whole word, or inside a path
        import re
        hit = re.search(r"(?<![A-Za-z0-9_])" + re.escape(value) + r"(?![A-Za-z0-9_])", text)
        check(f"the report does not contain the {label}", not hit, text[hit.start() - 40: hit.end() + 40] if hit else "")

# ---- failure cases are answers, not crashes
if os.geteuid() != 0:
    ro = lab / "readonly"
    ro.mkdir(); ro.chmod(0o500)
    c = detect.check_data_dir(ro / "sub")
    check("an unwritable data folder is reported as missing with a fix", c["status"] == "missing" and "LAUNCHER_DATA_DIR" in c["fix"], c)
    ro.chmod(0o700)
else:
    print("SKIP unwritable data folder (running as root)")
c = detect.check_data_dir(lab / "fresh" / "nested")
check("a missing data folder is created and judged writable", c["status"] == "ok" and (lab / "fresh" / "nested").is_dir(), c)
check("no probe file is left behind", not list((lab / "fresh" / "nested").glob(".detect-*")))

with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); s.listen(1)
    busy_port = s.getsockname()[1]
    check("a port that is in use is reported", "in use" in detect.check_port(busy_port)["detail"])
check("a free port is reported", "free" in detect.check_port(busy_port)["detail"])

# ---- the same report through the server, with "needs judgment"
apps_dir = lab / "apps"; apps_dir.mkdir(); (lab / "data2").mkdir()
entry(apps_dir, "a1", "Alpha", "Utility;")                 # a standard group: decided
entry(apps_dir, "a2", "Beta", "GTK;GNOME;Utility;")        # first category is a toolkit tag, but it lists Utility: a rule can place it
entry(apps_dir, "a3", "Gamma", "GTK;")                     # nothing standard at all: only the assistant could
entry(apps_dir, "a4", "Delta", "")                         # no categories: Other
entry(apps_dir, "a5", "Epsilon", "Graphics;")              # decided
PORT = 18784
BASE = f"http://127.0.0.1:{PORT}"
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(apps_dir), LAUNCHER_DATA_DIR=str(lab / "data2"))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def req(path, method="GET", body=None):
    h, d = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


try:
    for _ in range(60):
        try:
            req("/api/docs"); break
        except Exception:
            time.sleep(0.1)
    st, r = req("/api/detect")
    check("/api/detect answers with the report", st == 200 and len(r["checks"]) == len(rep["checks"]) and set(r["summary"]) == {"ok", "info", "warn", "missing"}, (st, list(r)))
    nj = r["needs_judgment"]
    check("three apps have no clear group", nj["count"] == 3, nj["count"])
    check("a rule places the one that lists a standard category", [(x["id"], x["suggested"]) for x in nj["rule"]] == [("a2", "Utility")], nj["rule"])
    check("the rule suggestion says where it came from", nj["rule"][0]["source"].startswith("rule:"), nj["rule"])
    check("the rest are left for the assistant", sorted(x["id"] for x in nj["ai_candidates"]) == ["a3", "a4"], nj["ai_candidates"])
    check("the allowed group list is closed and never offers Other", "Other" not in nj["allowed"] and "Utility" in nj["allowed"] and "Graphics" in nj["allowed"], nj["allowed"])
    st, again = req("/api/detect")
    check("the same machine gives the same needs-judgment answer", again["needs_judgment"] == nj)
    st, mv = req("/api/groups", "POST", {"action": "move", "app_id": "a3", "group": "Utility", "create": False})
    check("moving an app by hand takes it off the list", mv["ok"] and req("/api/detect")[1]["needs_judgment"]["count"] == 2)
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()

# ---- the command line prints the same thing
out = subprocess.run([sys.executable, "-I", str(ROOT / "detect.py"), "--json"], capture_output=True, text=True, timeout=120,
                     env=dict(os.environ, LAUNCHER_DATA_DIR=str(lab / "data3"), LAUNCHER_PORT="1"))
try:
    cli = json.loads(out.stdout)
    check("python3 detect.py --json prints a report", len(cli["checks"]) == len(rep["checks"]) and cli["needs_judgment"] is not None, out.stderr[-200:])
except ValueError:
    check("python3 detect.py --json prints a report", False, (out.stdout + out.stderr)[-300:])
txt = subprocess.run([sys.executable, "-I", str(ROOT / "detect.py")], capture_output=True, text=True, timeout=120,
                     env=dict(os.environ, LAUNCHER_DATA_DIR=str(lab / "data3"), LAUNCHER_PORT="1"))
check("python3 detect.py prints a readable report", "ok," in txt.stdout and "Python" in txt.stdout, txt.stdout[-200:])

if fails:
    print("\nFAILED: " + "; ".join(fails))
    sys.exit(1)
print("\nALL PASSED")
