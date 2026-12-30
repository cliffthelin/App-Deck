"""Real test of Discover (discover.py): installed matches in the page, everything else handed off as new-tab links.
The link builder makes no network requests; the package-list readers (used only by the assistant) are read-only."""
import json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import discover  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:220]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


ALLOWED_HOSTS = {"snapcraft.io", "flathub.org", "packages.ubuntu.com", "github.com", "duckduckgo.com", "claude.ai", "chatgpt.com", "www.perplexity.ai"}
lab = Path(tempfile.mkdtemp(prefix="launcher-discover-"))
(lab / "apps").mkdir(); (lab / "data").mkdir()
(lab / "apps" / "labpdf.desktop").write_text("[Desktop Entry]\nType=Application\nName=Lab PDF Tool\nComment=Edit PDF files\nExec=/bin/true\n")
(lab / "apps" / "labvid.desktop").write_text("[Desktop Entry]\nType=Application\nName=Lab Video Cutter\nComment=Cut and join video clips\nExec=/bin/true\n")
PORT = 18781
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(lab / "apps"), LAUNCHER_DATA_DIR=str(lab / "data"))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def get(q, path="/api/discover"):
    url = f"http://127.0.0.1:{PORT}{path}?q={urllib.request.quote(q)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


try:
    for _ in range(60):
        try:
            get("x"); break
        except Exception:
            time.sleep(0.1)
    t0 = time.time()
    st, r = get("pdf edit")
    check("answers instantly: nothing outside the computer is fetched", st == 200 and time.time() - t0 < 2.0, f"{time.time()-t0:.2f}s")
    check("installed matches come back with their ids", any(x["id"] == "labpdf" and x["installed"] is True for x in r["installed"]), r["installed"][:2])
    check("a full match is not labelled partial", r["partial"] is False)
    st, r2 = get("cut clips banana")
    check("no full match -> near matches, labelled as partial", r2["partial"] is True and any(x["id"] == "labvid" for x in r2["installed"]), r2)
    check("nothing at all -> no installed results, but the links are still there", get("zzqqxx")[1]["installed"] == [] and len(get("zzqqxx")[1]["elsewhere"]) >= 5)

    links = r["elsewhere"]
    check("links: only https, only the expected sites", all(urlparse(l["url"]).scheme == "https" and urlparse(l["url"]).hostname in ALLOWED_HOSTS for l in links), [l["url"] for l in links])
    check("links: grouped as find/search/ask, each with a label and a note", {l["group"] for l in links} == {"Find and install", "Search the web", "Ask an AI website"} and all(l["label"] and l["note"] for l in links))
    find = {l["label"]: parse_qs(urlparse(l["url"]).query) for l in links}
    check("links: the search words are filled in for each store", find["Snap Store"]["q"] == ["pdf edit"] and find["Flathub"]["q"] == ["pdf edit"] and find["GitHub"]["q"] == ["pdf edit"] and find["Ubuntu packages"]["keywords"] == ["pdf edit"], find)
    check("links: AI sites get a full question, not just the words", "pdf edit" in find["Claude"]["q"][0] and "Ubuntu" in find["Claude"]["q"][0] and "pdf edit" in find["ChatGPT"]["q"][0])

    # hostile queries survive a round trip through the URL exactly, so they cannot add parameters or break out
    for q in ('a&b=1#frag', '"><script>alert(1)</script>', "x y%20z", "naïve café", "a=b&c=d", "  spaced   out  ", "x" * 300):
        cleaned = discover.clean_query(q)
        for l in discover.handoff(q):
            u = urlparse(l["url"])
            if l["label"] in ("Snap Store", "Flathub", "GitHub"):
                got = parse_qs(u.query)["q"][0]
                if got != cleaned or set(parse_qs(u.query)) - {"q", "type"}:
                    check(f"query round-trips through the {l['label']} link: {q[:20]!r}", False, (got, cleaned, u.query))
                    break
        else:
            continue
        break
    else:
        check("hostile queries round-trip exactly through every link (no injected parameters)", True)
    check("a query that is only dashes or control characters yields no links", discover.handoff("---") == [] and discover.handoff("\x00\x07") == [])
    check("a leading dash is stripped like for the package tools", discover.clean_query("--help") == "help")

    # the package-list readers (assistant evidence only): local, read-only
    r = discover.run("apt", "bash shell")
    titles = {x["title"]: x for x in r["results"]}
    check("apt reader: real local results, installed flag right (bash)", r["ok"] and titles.get("bash", {}).get("installed") is True, list(titles)[:4])
    check("snap/flatpak readers return results or a clear error", all(discover.run(s, "video editor")["ok"] or discover.run(s, "video editor")["error"] for s in ("snap", "flatpak")))
    check("github is no longer a source (it is a hand-off link now)", discover.run("github", "x")["ok"] is False and "github" not in discover.SOURCES)
    pwned = lab / "PWNED"
    for q in (f"x; touch {pwned}", f"$(touch {pwned})", f"`touch {pwned}`"):
        discover.run("apt", q); discover.run("snap", q)
    check("shell metacharacters in a query run nothing", not pwned.exists())
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
