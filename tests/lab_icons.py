"""Real lab test: icon resolution, serving headers, uploads (incl. hostile ones), overrides, resets."""
import base64, json, os, stat, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

SERVER = str(Path(__file__).resolve().parent.parent / "server.py")
PORT = 18774
BASE = f"http://127.0.0.1:{PORT}"
lab = Path(tempfile.mkdtemp(prefix="launcher-icons-"))
apps, data = lab / "apps", lab / "data"
apps.mkdir(); data.mkdir()

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PNG2 = PNG + b"\x00" * 7          # a different (still PNG-signed) payload for the upload
GOOD_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect width="16" height="16" fill="red"/></svg>'
BAD_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
(lab / "real.png").write_bytes(PNG)
(lab / "good.svg").write_bytes(GOOD_SVG)
(lab / "evil.svg").write_bytes(BAD_SVG)
(lab / "notimage.png").write_text("this is not a PNG at all\n")
theme_name = None
for p in sorted(Path("/usr/share/icons/hicolor/48x48/apps").glob("*.png"))[:1]:
    theme_name = p.stem


def entry(name, icon):
    (apps / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name}\nExec=sleep 1\nIcon={icon}\n")


entry("labpng", lab / "real.png")
entry("labsvg", lab / "good.svg")
entry("labevilsvg", lab / "evil.svg")
entry("labfake", lab / "notimage.png")
entry("labpasswd", "/etc/passwd")
entry("labnone", "no-such-icon-name-xyz")
if theme_name:
    entry("labtheme", theme_name)

env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(apps), LAUNCHER_DATA_DIR=str(data))
srv = subprocess.Popen([sys.executable, "-I", SERVER], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:200]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def raw(path, method="GET", body=None, headers=None):
    h = dict(headers or {})
    d = None
    if method == "POST":
        h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def jreq(path, method="GET", body=None):
    st, h, b = raw(path, method, body)
    return st, (json.loads(b) if b else {})


def app_payload():
    return {a["id"]: a for a in jreq("/api/apps")[1]["apps"]}


try:
    for _ in range(60):
        try:
            jreq("/api/icons"); break
        except Exception:
            time.sleep(0.1)
    ap = app_payload()
    check("png icon resolved (icon flag set)", bool(ap["labpng"]["icon"]), ap["labpng"])
    check("svg icon resolved", bool(ap["labsvg"]["icon"]))
    check("svg with <script> NOT accepted", ap["labevilsvg"]["icon"] == "")
    check("file that is not an image NOT accepted (even named .png)", ap["labfake"]["icon"] == "")
    check("/etc/passwd as Icon= NOT served", ap["labpasswd"]["icon"] == "")
    check("unknown theme name -> no icon (emoji fallback)", ap["labnone"]["icon"] == "")
    if theme_name:
        check(f"theme icon '{theme_name}' found by name", bool(ap["labtheme"]["icon"]), ap["labtheme"])

    st, h, body = raw("/api/icon/labpng")
    check("png served with right type", st == 200 and h["Content-Type"] == "image/png" and body == PNG, (st, h.get("Content-Type")))
    check("nosniff + revalidate headers", h.get("X-Content-Type-Options") == "nosniff" and h.get("Cache-Control") == "no-cache")
    st2, _, _ = raw("/api/icon/labpng", headers={"If-None-Match": h["ETag"]})
    check("ETag revalidation -> 304", st2 == 304, st2)
    st, h, body = raw("/api/icon/labsvg")
    check("svg served as image/svg+xml with locked-down CSP", st == 200 and h["Content-Type"] == "image/svg+xml" and "default-src 'none'" in h.get("Content-Security-Policy", "") and "sandbox" in h["Content-Security-Policy"], h)
    check("fake image -> 404", raw("/api/icon/labfake")[0] == 404)
    check("/etc/passwd icon -> 404", raw("/api/icon/labpasswd")[0] == 404)
    check("unknown id -> 404", raw("/api/icon/nope")[0] == 404)
    check("path traversal id -> 404", raw("/api/icon/..%2f..%2fetc%2fpasswd")[0] == 404)

    # uploads
    b64 = lambda b: base64.b64encode(b).decode()
    st, r = jreq("/api/icon-upload", "POST", {"id": "labpng", "data": b64(PNG2)})
    check("valid PNG upload accepted", st == 200 and r["files"] == ["labpng"], r)
    st, h, body = raw("/api/icon/labpng")
    check("override wins over the app's own icon", body == PNG2, len(body))
    check("payload marks the override", app_payload()["labpng"]["icon"] == "override")
    f = data / "icons" / "labpng.png"
    check("uploaded file stored privately (0600) in icons/", f.exists() and stat.S_IMODE(f.stat().st_mode) == 0o600 and stat.S_IMODE(f.parent.stat().st_mode) == 0o700)
    check("GET /api/icons: emoji only, files listed apart", jreq("/api/icons")[1] == {"overrides": {}, "files": ["labpng"]}, jreq("/api/icons")[1])

    check("non-image bytes rejected", jreq("/api/icon-upload", "POST", {"id": "labpng", "data": b64(b"hello world")})[0] == 400)
    check("SVG with script rejected", jreq("/api/icon-upload", "POST", {"id": "labpng", "data": b64(BAD_SVG)})[0] == 400)
    check("invalid base64 rejected", jreq("/api/icon-upload", "POST", {"id": "labpng", "data": "***not base64***"})[0] == 400)
    check("too-large image rejected", jreq("/api/icon-upload", "POST", {"id": "labpng", "data": b64(PNG + b"\x00" * (520 * 1024))})[0] == 400)
    check("upload for unknown app rejected", jreq("/api/icon-upload", "POST", {"id": "nope", "data": b64(PNG)})[0] == 404)
    check("rejected uploads did not replace the good one", raw("/api/icon/labpng")[2] == PNG2)
    st, r = jreq("/api/icon-upload", "POST", {"id": "labpng", "data": b64(GOOD_SVG)})
    check("SVG upload replaces the PNG (one image per app)", st == 200 and not (data / "icons" / "labpng.png").exists() and (data / "icons" / "labpng.svg").exists(), r)

    # emoji override removes the upload; reset restores the app's own icon
    st, r = jreq("/api/icons", "POST", {"id": "labpng", "icon": "🔥"})
    ap = app_payload()
    check("emoji override: icon flag cleared, upload deleted", st == 200 and ap["labpng"]["icon"] == "" and not list((data / "icons").glob("labpng.*")) and r["overrides"] == {"labpng": "🔥"}, (r, ap["labpng"]["icon"]))
    check("emoji override: no image served", raw("/api/icon/labpng")[0] == 404)
    st, r = jreq("/api/icons", "POST", {"id": "labpng", "icon": ""})
    check("reset: app's own icon is back", app_payload()["labpng"]["icon"] != "" and raw("/api/icon/labpng")[2] == PNG and r["overrides"] == {} and r["files"] == [], r)
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
