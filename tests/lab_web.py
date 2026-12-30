"""Real network test of the 'look up online' path: a handful of public pages, via the real server."""
import json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path
SERVER = str(Path(__file__).resolve().parent.parent / "server.py"); PORT = 18775; BASE = f"http://127.0.0.1:{PORT}"
data = Path(tempfile.mkdtemp(prefix="launcher-web-"))
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_DATA_DIR=str(data))
srv = subprocess.Popen([sys.executable, "-I", SERVER], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
fails = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:300]}]" if detail and not cond else ""))
    if not cond: fails.append(name)
def req(path, method="GET", body=None):
    h, d = {}, None
    if method == "POST": h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp: return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"{}")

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
        try: req("/api/icons"); break
        except Exception: time.sleep(0.1)
    apps = {a["id"]: a for a in req("/api/apps")[1]["apps"]}
    SNAP_ID = next((i for i, a in apps.items() if "/snap/bin/" in a.get("exec", "")), None)
    FLAT_ID = flathub_app_id(apps)
    subject = SNAP_ID or FLAT_ID or next(iter(apps))
    st, j = req(f"/api/info?id={subject}&kind=app")
    check("modal data has no web section before a lookup (no silent network)", j["web"] is None)
    t = time.time(); st, r = req("/api/details-web", "POST", {"id": subject, "kind": "app"}); took = time.time() - t
    w = r["web"]
    print(f"   lookup took {took:.1f}s; pages={[(p['label'], (p['description'] or '')[:70]) for p in w['pages']]} errors={w['errors']}")
    if SNAP_ID and any("timed out" in e or "HTTP 5" in e for e in w["errors"]):
        print("SKIP snap page checks (snapcraft.io timed out or failed on its side)")
    elif SNAP_ID:
        check("snap: snapcraft.io page read", any(p["label"] == "snapcraft.io page" for p in w["pages"]), w["errors"])
        check("snap: a description came from the page", any(p["description"] for p in w["pages"]), w["pages"])
    else:
        print("SKIP snap page checks (no snap app installed)")
    st, j = req(f"/api/info?id={subject}&kind=app")
    check("result is now saved (served with no network)", j["web"] is not None and j["web"]["fetched_at"] == w["fetched_at"])
    if FLAT_ID:
        st, r = req("/api/details-web", "POST", {"id": FLAT_ID, "kind": "app"}); w2 = r["web"]
        print(f"   flatpak: pages={[(p['label'], (p['description'] or '')[:60]) for p in w2['pages']]} errors={w2['errors']}")
        check("flatpak: a page was read (Flathub or the project homepage)", len(w2["pages"]) >= 1, w2["errors"])
    # GitHub path: user-saved repo link -> README + releases feed
    target = subject
    req("/api/details-override", "POST", {"id": target, "homepage": "https://github.com/BurntSushi/ripgrep"})
    st, r = req("/api/details-web", "POST", {"id": target, "kind": "app"}); w3 = r["web"]
    print(f"   github: repo={w3['github']} release={w3['release']} readme={(w3['readme'] or {}).get('excerpt','')[:80]!r} errors={w3['errors']}")
    check("github: README excerpt read", bool(w3["readme"] and len(w3["readme"]["excerpt"]) > 40), w3["errors"])
    check("github: latest release read from releases.atom", bool(w3["release"] and w3["release"]["version"] and (w3["release"]["url"] or "").startswith("https://github.com/")), w3["errors"])
    check("excerpt is plain text", "<" not in w3["readme"]["excerpt"] and "![" not in w3["readme"]["excerpt"])
    # changing the saved link drops the old lookup
    req("/api/details-override", "POST", {"id": target, "homepage": ""})
    check("clearing the link drops the saved lookup", req(f"/api/info?id={target}&kind=app")[1]["web"] is None)
    # a bad link can't make the server fetch anything private
    st, r = req("/api/details-override", "POST", {"id": target, "homepage": "https://127.0.0.1/admin"})
    st, r = req("/api/details-web", "POST", {"id": target, "kind": "app"})
    check("a saved private-address link is refused at fetch time", any("non-public" in e or "refused" in e for e in r["web"]["errors"]), r["web"]["errors"])
    check("unknown id -> 404", req("/api/details-web", "POST", {"id": "nope", "kind": "app"})[0] == 404)
finally:
    srv.terminate()
    try: srv.wait(timeout=5)
    except subprocess.TimeoutExpired: srv.kill()
print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
