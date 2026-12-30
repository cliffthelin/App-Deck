"""Real test of the Help guides: which files /api/docs will serve, that nothing outside docs/ can be reached, that every guide link
points at a guide that exists, and that the page loads the Help script. Throwaway data and desktop entries only."""
import json, os, re, subprocess, sys, tempfile, time, urllib.parse, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import helpdocs  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:220]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


lab = Path(tempfile.mkdtemp(prefix="launcher-help-"))
(lab / "apps").mkdir(); (lab / "data").mkdir()
(lab / "apps" / "labapp.desktop").write_text("[Desktop Entry]\nType=Application\nName=Lab App\nExec=/bin/true\nCategories=Utility;\n")
PORT = 18783
BASE = f"http://127.0.0.1:{PORT}"
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(lab / "apps"), LAUNCHER_DATA_DIR=str(lab / "data"))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def get(path, raw=False):
    try:
        with urllib.request.urlopen(BASE + path, timeout=15) as resp:
            body = resp.read()
            return resp.status, (body if raw else json.loads(body or b"{}"))
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return exc.code, (body if raw else json.loads(body or b"{}"))


try:
    for _ in range(60):
        try:
            get("/api/docs"); break
        except Exception:
            time.sleep(0.1)

    st, j = get("/api/docs")
    docs = j.get("docs", [])
    names = [d["name"] for d in docs]
    check("the guides are listed in reading order", st == 200 and len(docs) >= 6 and names == sorted(names) and names[0].startswith("00-"), names)
    check("every guide has a title and a one-line summary", all(d["title"] and d["summary"] for d in docs), docs)

    texts = {}
    for d in docs:
        st, doc = get(f"/api/docs/{d['name']}")
        texts[d["name"]] = doc.get("markdown", "")
        if st != 200 or not doc.get("markdown", "").startswith("# "):
            check(f"guide {d['name']} is readable", False, (st, doc))
    check("every guide can be read", len(texts) == len(docs) and all(texts.values()))

    links = {(n, m) for n, t in texts.items() for m in re.findall(r"\]\(doc:([0-9a-z-]+)\)", t)}
    check("guides link to each other", len(links) >= 5, links)
    check("every guide link points at a guide that exists", all(m in texts for _, m in links), [x for x in links if x[1] not in texts])
    check("every guide is reachable from the start page", all(n in {m for s, m in links if s == names[0]} or n == names[0] for n in names), names)
    check("every external link in a guide is https", not re.findall(r"\]\((?!doc:|https://)[^)]+\)", "\n".join(texts.values())))

    for bad in ("../server", "..%2Fserver", "%2e%2e/server", "00-start-here.md", "00-start-here/../../server", "00-START-HERE", "x", "99-nothing-here",
                "00-start-here%00", "00-start-here%0a", "", "00-start-here/"):
        st, _ = get(f"/api/docs/{bad}")
        check(f"not a guide: {bad!r} -> 404", st == 404, st)
    check("the folder itself is not listed as a file", get("/api/docs/")[0] == 404)

    # a link in docs/ must never let a request leave docs/
    tmp = Path(tempfile.mkdtemp(prefix="launcher-help-links-"))
    (tmp / "secret.md").write_text("# secret\n")
    link = tmp / "99-link.md"
    link.symlink_to(tmp / "secret.md")
    check("a symbolic link is refused", helpdocs._text(link) is None)
    big = tmp / "98-big.md"
    big.write_text("# big\n" + "x" * (helpdocs.MAX_BYTES + 10))
    check("an oversized file is refused", helpdocs._text(big) is None)
    check("a normal file is read", helpdocs._text(tmp / "secret.md") == "# secret\n")

    st, page = get("/", raw=True)
    html = page.decode("utf-8", "replace")
    check("the page loads the Help script and styles", "/static/ext-help.js" in html and "/static/ext-help.css" in html)
    sidebar = (ROOT / "static" / "ext-sidebar.js").read_text()
    check("the sidebar has a Help entry", 'toggleButton("@help", "Help"' in sidebar and '"@help"' in sidebar.split("const VIEWS")[1][:80])
    check("the Help script is served", get("/static/ext-help.js", raw=True)[0] == 200 and get("/static/ext-help.css", raw=True)[0] == 200)
    js = (ROOT / "static" / "ext-help.js").read_text()
    check("the guide renderer never builds HTML from text", "innerHTML" not in js and "insertAdjacentHTML" not in js and "document.write" not in js)
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()

if fails:
    print("\nFAILED: " + "; ".join(fails))
    sys.exit(1)
print("\nALL PASSED")
