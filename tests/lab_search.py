"""Real test of installed search (search.py): name vs name+description, ranking, and the HTTP endpoint."""
import json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:200]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


lab = Path(tempfile.mkdtemp(prefix="launcher-search-"))
(lab / "apps").mkdir(); (lab / "data").mkdir()
entries = {
    "videoedit": ("Clipcutter", "Video editor", "Keywords=film;cut;timeline;\nGenericName=Video Editor\nCategories=AudioVideo;Video;"),
    "pdfview": ("Pageviewer", "Document viewer for PDF files", "Keywords=pdf;postscript;\nCategories=Office;Viewer;"),
    "pdfedit": ("PDF Studio", "Edit and merge PDF documents", "Categories=Office;"),
    "calc": ("Calculator", "Perform arithmetic", "Categories=Utility;"),
    "videoplayer": ("Video Player", "Watch movies", "Categories=AudioVideo;"),
}
for i, (n, c, extra) in entries.items():
    (lab / "apps" / f"{i}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={n}\nComment={c}\nExec=/bin/true\n{extra}\n")
PORT = 18780
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(lab / "apps"), LAUNCHER_DATA_DIR=str(lab / "data"))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def req(path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def ids(q, mode):
    st, r = req(f"/api/search?q={urllib.request.quote(q)}&mode={mode}")
    return [m["id"] for m in r.get("results", [])]


try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)
    check("name mode: finds by the app's name", ids("clipc", "name") == ["videoedit"], ids("clipc", "name"))
    check("name mode: does NOT look in the description", ids("pdf", "name") == ["pdfedit"], ids("pdf", "name"))
    check("name mode: a word in the description only is not a match", ids("movies", "name") == [])
    check("desc mode: finds by description", ids("movies", "desc") == ["videoplayer"], ids("movies", "desc"))
    check("desc mode: finds by keyword", ids("timeline", "desc") == ["videoedit"], ids("timeline", "desc"))
    check("desc mode: finds by generic name", "videoedit" in ids("editor", "desc"))
    check("desc mode: pdf finds name, description and keyword matches", set(ids("pdf", "desc")) == {"pdfedit", "pdfview"}, ids("pdf", "desc"))
    check("a name match ranks above a description match", ids("pdf", "desc")[0] == "pdfedit", ids("pdf", "desc"))
    check("every word must match (AND)", ids("pdf merge", "desc") == ["pdfedit"], ids("pdf merge", "desc"))
    check("unknown words match nothing", ids("zzzqqq", "desc") == [])
    check("empty query returns nothing", ids("", "desc") == [] and ids("   ", "name") == [])
    check("case is ignored", ids("CLIPCUTTER", "name") == ["videoedit"])
    check("bad mode is a 400", req("/api/search?q=x&mode=magic")[0] == 400)
    st, r = req("/api/search?q=pdf&mode=desc")
    check("results say where they matched", all(m["where"] for m in r["results"]) and "keywords" in next(m for m in r["results"] if m["id"] == "pdfview")["where"], r)
    # a cached description the launcher read earlier becomes searchable
    d = req("/api/info?id=calc&kind=app")
    check("details are readable for the app", d[0] == 200)
    real_services = [s["id"] for s in req("/api/apps")[1]["services"]]
    if "cups.service" in real_services:
        hits = req("/api/search?q=cups&mode=name")[1]["results"]
        check("services are searched too", any(m["kind"] == "service" and m["id"] == "cups.service" for m in hits), hits)
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
