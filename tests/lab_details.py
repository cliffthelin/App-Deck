"""Real test of /api/info (details tier 1) against this machine's real apps (read-only), isolated data dir."""
import json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

SERVER = str(Path(__file__).resolve().parent.parent / "server.py")
PORT = 18772
BASE = f"http://127.0.0.1:{PORT}"
data = Path(tempfile.mkdtemp(prefix="launcher-details-"))
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_DATA_DIR=str(data))      # real app dirs, throwaway data dir
srv = subprocess.Popen([sys.executable, "-I", SERVER], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:160]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def req(path, method="GET", body=None):
    h, d = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=90) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def info(id_, kind="app", extra=""):
    return req(f"/api/info?id={id_}&kind={kind}{extra}")



def flathub_app_id(apps):
    """An installed flatpak that came from Flathub (the only remote whose store page and metadata these checks can rely on)."""
    try:
        out = subprocess.run(["flatpak", "list", "--app", "--columns=application,origin"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    hub = {p[0] for p in (l.split() for l in out.splitlines()) if len(p) >= 2 and p[1] == "flathub"}
    return next((i for i, a in apps.items() if "flatpak run" in a.get("exec", "") and any(h in a["exec"] or h == i for h in hub)), None)


try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)
    apps = {a["id"]: a for a in req("/api/apps")[1]["apps"]}

    # Any installed snap / flatpak app will do: the test finds one on this machine instead of naming one.
    SNAP_ID = next((i for i, a in apps.items() if "/snap/bin/" in a.get("exec", "")), None)
    FLAT_ID = flathub_app_id(apps)
    snap_name = re.search(r"/snap/bin/([A-Za-z0-9_.-]+)", apps[SNAP_ID]["exec"]).group(1) if SNAP_ID else None
    store_up = "store-url" in subprocess.run(["snap", "info", snap_name], capture_output=True, text=True, timeout=60).stdout if SNAP_ID else False
    if SNAP_ID and not store_up:
        print("SKIP snap checks (the snap store is not answering `snap info` right now)")
    if not SNAP_ID:
        print("SKIP snap checks (no snap app installed)")
    if SNAP_ID and store_up:
        st, j = info(SNAP_ID); d = j["details"]
        check("snap: origin + summary + store page", d["origin"]["type"] == "snap" and d["summary"] and (d["homepage"] or "").startswith("https://snapcraft.io/"), d)
        check("snap: installed version read", bool(d["installed_version"]), d)
        check("snap: source recorded", any("snap info" in s["label"] for s in d["sources"]), d["sources"])
    if not FLAT_ID:
        print("SKIP flatpak checks (no Flathub flatpak installed)")
    if FLAT_ID:
        d = info(FLAT_ID)[1]["details"]
        check("flatpak: origin + description from AppStream", d["origin"]["type"] == "flatpak" and d["description"] and d["homepage"], d)
        check("flatpak: licence is readable (no LicenseRef= URL)", "LicenseRef" not in (d["license"] or ""), d["license"])
        check("flatpak: flathub download page", (d["download_url"] or "").startswith("https://flathub.org/apps/"), d["download_url"])
    def dpkg_owns(a):
        f = a.get("desktop_file") or ""
        return bool(shutil.which("dpkg")) and f.startswith("/usr/share/applications/") and subprocess.run(["dpkg", "-S", f], capture_output=True).returncode == 0
    DEB_ID = next((i for i, a in apps.items() if dpkg_owns(a)), None)
    if DEB_ID:
        d = info(DEB_ID)[1]["details"]
        check("deb: package + version + repository", d["origin"]["type"] == "deb" and d["installed_version"] and d["repository"], d)
        check("deb: maintainer has no email", "<" not in (d["publisher"] or ""), d["publisher"])
    else:
        print("SKIP deb checks (no dpkg-owned app found)")
    for i in list(apps)[:80]:                     # an app that came from nowhere known: only its .desktop data may be shown
        d = info(i)[1]["details"]
        if d["origin"]["type"] == "manual":
            check("manual: only .desktop data, nothing invented", d["summary"] == apps[i]["comment"] and d["description"] is None and d["license"] is None, d)
            break
    else:
        print("SKIP manual-origin check (every app has a known origin)")

    # all links in details are https only
    allurls = [u for key in ("homepage", "download_url", "contact") for u in [d.get(key)] if u]
    check("links are https only", all(u.startswith("https://") for u in allurls), allurls)

    # cache + refresh
    import sqlite3
    _c = sqlite3.connect(data / "launcher.sqlite")
    cache = [r[0] for r in _c.execute("select cache_key from details_cache")]
    _c.close()
    check("results cached in the database", any(f"app:{i}" in cache for i in (SNAP_ID, FLAT_ID) if i), cache[:3])
    warm_id = SNAP_ID or FLAT_ID or next(iter(apps))
    t0 = time.time(); info(warm_id); warm = time.time() - t0
    check("second read is served from cache (fast)", warm < 0.5, f"{warm:.2f}s")
    check("refresh=1 re-reads", info(warm_id, "app", "&refresh=1")[0] == 200)

    # per-app homepage override
    target = SNAP_ID or FLAT_ID or next(iter(apps))
    check("http:// homepage rejected", req("/api/details-override", "POST", {"id": target, "homepage": "http://example.com"})[0] == 400)
    check("javascript: homepage rejected", req("/api/details-override", "POST", {"id": target, "homepage": "javascript:alert(1)"})[0] == 400)
    st, r = req("/api/details-override", "POST", {"id": target, "homepage": "https://github.com/example/project"})
    check("https homepage saved and used", st == 200 and r["details"]["user_homepage"] == "https://github.com/example/project" and r["details"]["homepage"] == "https://github.com/example/project", r)
    check("override survives a fresh read", info(target)[1]["details"]["user_homepage"] == "https://github.com/example/project")
    st, r = req("/api/details-override", "POST", {"id": target, "homepage": ""})
    check("empty value clears it", st == 200 and r["details"]["user_homepage"] is None, r)
    check("unknown id -> 404", info("no_such_app_xyz")[0] == 404)
    check("GET never runs an update (no sudo in output)", "sudo: " not in json.dumps(info(target)[1].get("update", {})))
    # /api/search is now the installed-apps search (search.py); it must never reach Google or any web page
    st, r = req("/api/search?q=x")
    check("/api/search is local-only (no Google, no web results)", st == 200 and "google" not in json.dumps(r).lower(), (st, r))
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
