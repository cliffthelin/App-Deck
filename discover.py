"""Discover: search what is installed, and HAND OFF everything outside to new browser tabs.

The launcher is a browser app whose job is to organise your apps, give good details about them and search
them. It does not try to be a store, and it never shows other sites' results inside itself. So:

  * "On this computer": your apps and services matching the search (in the page).
  * "Look elsewhere": links that open a NEW TAB on the right site with your search already filled in
    (Snap Store, Flathub, Ubuntu packages, GitHub, a web search, and AI sites with your question typed in).
    Nothing is fetched or embedded: the launcher only builds the address, your browser does the rest.

The package-list readers further down (apt, snap, flatpak) are NOT shown in the page; the assistant can optionally
read them as extra evidence. Queries are passed to programs as plain arguments, never through a shell.
"""

import re
import subprocess
from urllib.parse import quote, quote_plus

import search

SOURCES = ("installed", "apt", "snap", "flatpak")           # package-list readers (the assistant's optional evidence)
LABELS = {"installed": "On this computer", "apt": "Ubuntu packages (apt)", "snap": "Snap Store", "flatpak": "Flathub (flatpak)"}
MAX_QUERY = 80
LIMITS = {"apt": 25, "snap": 15, "flatpak": 15, "installed": 40}
TIMEOUTS = {"apt": 15, "snap": 25, "flatpak": 40}


def clean_query(q) -> str:
    q = re.sub(r"[\x00-\x1f\x7f]", " ", q if isinstance(q, str) else "")
    q = " ".join(q.split()).lstrip("-").strip()           # a leading dash could be read as an option
    return q[:MAX_QUERY]


def _run(argv, timeout):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return None, "not installed on this computer"
    except subprocess.TimeoutExpired:
        return None, f"took longer than {timeout} s"
    except OSError as exc:
        return None, str(exc)
    if proc.returncode not in (0, 1):                      # apt-cache/snap exit 1 for "nothing found"
        return None, (proc.stderr or "failed").strip().splitlines()[0][:160]
    return proc.stdout or "", ""


def _item(source, title, summary, **extra):
    return {"source": source, "title": title, "summary": summary, "installed": None, "id": None, "kind": None,
            "install_cmd": None, "url": None, **extra}


# --------------------------------------------------------------------------- installed

def search_installed(q, apps, services, store):
    hits = search.search(q, "desc", apps, services, store, LIMITS["installed"])
    return [_item("installed", h["name"], h["comment"], installed=True, id=h["id"], kind=h["kind"]) for h in hits], ""


# --------------------------------------------------------------------------- apt

def search_apt(q):
    words = q.lower().split()
    out, err = _run(["apt-cache", "search", *words], TIMEOUTS["apt"])
    if out is None:
        return [], err
    rows = []
    for line in out.splitlines():
        pkg, _, summary = line.partition(" - ")
        if pkg and re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", pkg):
            name_hits = sum(1 for w in words if w in pkg)
            rows.append((-(name_hits * 2 + sum(1 for w in words if pkg.startswith(w)) * 2), len(pkg), pkg, summary))
    rows.sort()
    rows = rows[:LIMITS["apt"]]
    installed = set()
    if rows:
        st, _ = _run(["dpkg-query", "-W", "-f=${Package} ${db:Status-Abbrev}\n", *[r[2] for r in rows]], 10)
        installed = {ln.split()[0] for ln in (st or "").splitlines() if ln.endswith("ii ") or ln.split()[-1:] == ["ii"]}
    return [_item("apt", pkg, summary, installed=pkg in installed, install_cmd=f"sudo apt install {pkg}")
            for _, _, pkg, summary in rows], ""


# --------------------------------------------------------------------------- snap

def search_snap(q):
    out, err = _run(["snap", "find", q], TIMEOUTS["snap"])
    if out is None:
        return [], err
    lines = [ln for ln in out.splitlines() if ln.strip()]
    if not lines or not lines[0].startswith("Name"):
        return [], ""
    head = lines[0]
    cols = [head.index(c) for c in ("Name", "Version", "Publisher", "Notes", "Summary") if c in head]
    if len(cols) < 5:
        return [], "unexpected output from snap find"
    have, _ = _run(["snap", "list"], 15)
    installed = {ln.split()[0] for ln in (have or "").splitlines()[1:] if ln.split()}
    items = []
    for ln in lines[1:LIMITS["snap"] + 1]:
        name, version, publisher, notes, summary = (ln[a:b].strip() for a, b in zip(cols, cols[1:] + [None]))
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
            continue
        cmd = f"sudo snap install {name}" + (" --classic" if "classic" in notes else "")
        items.append(_item("snap", name, summary, installed=name in installed, install_cmd=cmd,
                           url=f"https://snapcraft.io/{name}", meta={"version": version, "publisher": publisher.rstrip("*✓")}))
    return items, ""


# --------------------------------------------------------------------------- flatpak

def search_flatpak(q):
    out, err = _run(["flatpak", "search", "--columns=name,description,application,version,remotes", q], TIMEOUTS["flatpak"])
    if out is None:
        return [], err
    have, _ = _run(["flatpak", "list", "--app", "--columns=application"], 15)
    installed = {ln.strip() for ln in (have or "").splitlines() if ln.strip()}
    items = []
    for ln in out.splitlines():
        cols = ln.split("\t")
        if len(cols) < 5 or not re.fullmatch(r"[A-Za-z0-9_.-]+", cols[2].strip()):
            continue
        name, summary, app_id, version, remotes = (c.strip() for c in cols[:5])
        remote = remotes.split(",")[0] or "flathub"
        items.append(_item("flatpak", name, summary, installed=app_id in installed, install_cmd=f"flatpak install {remote} {app_id}",
                           url=f"https://flathub.org/apps/{app_id}" if remote == "flathub" else None,
                           meta={"id": app_id, "version": version, "remote": remote}))
        if len(items) >= LIMITS["flatpak"]:
            break
    return items, ""


# --------------------------------------------------------------------------- the entry point

def run(source: str, q, apps=(), services=(), store=None) -> dict:
    """One source's results: {"source", "label", "query", "ok", "results", "error"}. Never raises."""
    q = clean_query(q)
    base = {"source": source, "label": LABELS.get(source, source), "query": q, "ok": True, "results": [], "error": ""}
    if source not in SOURCES:
        return {**base, "ok": False, "error": "unknown source"}
    if not search.tokens(q):
        return base
    try:
        if source == "installed":
            results, err = search_installed(q, apps, services, store)
        elif source == "apt":
            results, err = search_apt(q)
        elif source == "snap":
            results, err = search_snap(q)
        else:
            results, err = search_flatpak(q)
    except Exception as exc:                                # one broken source must never break the others
        return {**base, "ok": False, "error": f"{source} search failed: {exc!r}"}
    return {**base, "ok": not err, "results": results, "error": err}


# --------------------------------------------------------------------------- hand-offs (new tabs)

def _ask_prompt(q: str) -> str:
    return (f"What are good apps for Ubuntu Linux for: {q}? For each one say what it does, whether it is free, "
            f"and how to install it (apt, snap or flatpak).")


def handoff(q) -> list:
    """Links that open a new tab with the search filled in. Only https, only these sites, query URL-encoded."""
    q = clean_query(q)
    if not search.tokens(q):
        return []
    e, p = quote_plus(q), quote_plus(_ask_prompt(q))
    return [
        {"group": "Find and install", "label": "Snap Store", "note": "snap packages", "url": f"https://snapcraft.io/search?q={e}"},
        {"group": "Find and install", "label": "Flathub", "note": "flatpak apps", "url": f"https://flathub.org/apps/search?q={e}"},
        {"group": "Find and install", "label": "Ubuntu packages", "note": "apt packages",
         "url": f"https://packages.ubuntu.com/search?keywords={e}&searchon=names&suite=all&section=all"},
        {"group": "Find and install", "label": "GitHub", "note": "open-source projects", "url": f"https://github.com/search?q={e}&type=repositories"},
        {"group": "Search the web", "label": "DuckDuckGo", "note": "best Linux apps for this",
         "url": f"https://duckduckgo.com/?q={quote_plus(q + ' linux app')}"},
        {"group": "Ask an AI website", "label": "Claude", "note": "opens with your question typed in", "url": f"https://claude.ai/new?q={p}"},
        {"group": "Ask an AI website", "label": "ChatGPT", "note": "opens with your question typed in", "url": f"https://chatgpt.com/?q={p}"},
        {"group": "Ask an AI website", "label": "Perplexity", "note": "opens with your question typed in", "url": f"https://www.perplexity.ai/search?q={p}"},
    ]


def lookup(q, apps, services, store) -> dict:
    """The Discover page: what you have (in the page) + where to look for more (new tabs)."""
    q = clean_query(q)
    mine, _ = search_installed(q, apps, services, store) if search.tokens(q) else ([], "")
    partial = False
    if not mine and search.tokens(q):                                   # nothing matched every word: show near matches, labelled
        words = search.keywords(q) or search.tokens(q)
        near = search.search_any(words, apps, services, store, 12)
        mine = [_item("installed", m["name"], m["comment"], installed=True, id=m["id"], kind=m["kind"]) for m in near]
        partial = bool(mine)
    return {"query": q, "installed": mine, "partial": partial, "elsewhere": handoff(q)}
