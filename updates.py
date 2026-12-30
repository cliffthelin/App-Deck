"""Update checking for installed apps: read-only.

For every app we work out where it came from (snap / flatpak / deb / manual), read the installed
version and the newest available version from the package manager's own data, and remember the
command that would update it. Nothing here installs or changes anything; applying an update is a
separate, explicit step (apply_argv) that the server only runs after the user confirms.

  snap     `snap list`, `snap refresh --list`
  flatpak  `flatpak list`, `flatpak remote-ls --updates`
  deb      `dpkg -S` (owner), `dpkg-query -W` (installed), `apt list --upgradable`
           (apt's last package-list refresh: we do not run `apt update`, that needs root)
  manual   no source known (AppImage, script ...)
"""

import os
import re
import subprocess
import time
from pathlib import Path

PKG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]*")      # used with fullmatch: `$` would accept a trailing newline
SNAP_BIN_RE = re.compile(r"/snap/bin/([A-Za-z0-9_.-]+)")
SNAP_DIR_RE = re.compile(r"/snap/([A-Za-z0-9_.-]+)/")
FLATPAK_RE = re.compile(r"flatpak\s+run\s+(?:--?\S+\s+)*([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+)")
LIST_TTL = 300   # seconds a package-manager listing is reused

_cache = {}


_C_LOCALE = {**os.environ, "LC_ALL": "C", "LANG": "C"}      # package-manager output is parsed, so keep it in English


def _run(argv, timeout=60):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=_C_LOCALE)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _cached(key, fn, force=False):
    hit = _cache.get(key)
    if hit and not force and time.monotonic() - hit[0] < LIST_TTL:
        return hit[1]
    value = fn()
    _cache[key] = (time.monotonic(), value)
    return value


def clear_cache():
    _cache.clear()


# --------------------------------------------------------------------------- origins

def _deb_owners(paths):
    """path -> owning package, with ONE dpkg call for all paths."""
    paths = sorted({p for p in paths if p and (p.startswith("/usr/") or p.startswith("/opt/") or p.startswith("/etc/"))})
    if not paths:
        return {}
    try:
        proc = subprocess.run(["dpkg", "-S", *paths], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    owners = {}
    for line in (proc.stdout or "").splitlines():
        head, sep, path = line.partition(": ")
        if sep and path in paths:
            owners[path] = head.split(",")[0].split(":")[0].strip()
    return owners


def origins(apps) -> dict:
    """app id -> {"type": snap|flatpak|deb|manual, "package": name|None}."""
    result, need_deb = {}, []
    for a in apps:
        exec_str = a.get("exec") or ""
        desktop = a.get("desktop_file") or ""
        m = SNAP_BIN_RE.search(exec_str) or SNAP_DIR_RE.search(exec_str)
        fm = FLATPAK_RE.search(exec_str)
        if m:
            result[a["id"]] = {"type": "snap", "package": m.group(1)}
        elif desktop.startswith("/var/lib/snapd/desktop/applications/"):
            result[a["id"]] = {"type": "snap", "package": Path(desktop).stem.split("_")[0]}
        elif fm:
            result[a["id"]] = {"type": "flatpak", "package": fm.group(1)}
        else:
            need_deb.append(a)
    owners = _deb_owners([p for a in need_deb for p in (a.get("desktop_file"), a.get("target"))])
    for a in need_deb:
        pkg = owners.get(a.get("desktop_file") or "") or owners.get(a.get("target") or "")
        result[a["id"]] = {"type": "deb", "package": pkg} if pkg else {"type": "manual", "package": None}
    return result


# --------------------------------------------------------------------------- listings

def _installed_debs(pkgs):
    pkgs = sorted({p for p in pkgs if p and PKG_RE.fullmatch(p)})
    if not pkgs:
        return {}
    out = _run(["dpkg-query", "-W", "-f=${Package}\t${Version}\n", *pkgs], timeout=60)
    versions = {}
    for ln in (out or "").splitlines():
        name, _, ver = ln.partition("\t")
        if ver:
            versions[name] = ver
    return versions


def _apt_upgradable():
    out = _run(["apt", "list", "--upgradable"], timeout=60)
    if out is None:
        return None
    up = {}
    for ln in out.splitlines():
        m = re.match(r"^(\S+?)/\S+\s+(\S+)\s+\S+\s+\[upgradable from:\s+(\S+?)\]", ln)
        if m:
            up[m.group(1)] = {"available": m.group(2), "installed": m.group(3)}
    return up


def _snap_state():
    listed = _run(["snap", "list"], timeout=30)
    refresh = _run(["snap", "refresh", "--list"], timeout=60)
    if listed is None:
        return None
    installed = {}
    for ln in listed.splitlines()[1:]:
        cols = ln.split()
        if len(cols) >= 2:
            installed[cols[0]] = cols[1]
    pending = {}
    if refresh is not None:
        for ln in [x for x in refresh.splitlines() if x.strip()][1:]:
            cols = ln.split()
            if len(cols) >= 2:
                pending[cols[0]] = cols[1]
    return {"installed": installed, "pending": pending if refresh is not None else None}


def _flatpak_state():
    listed = _run(["flatpak", "list", "--app", "--columns=application,version"], timeout=30)
    updates = _run(["flatpak", "remote-ls", "--updates", "--columns=application,version"], timeout=60)
    if listed is None:
        return None

    def parse(text):
        rows = {}
        for ln in (text or "").splitlines():
            cols = re.split(r"\t+|\s{2,}", ln.strip())
            if cols and cols[0]:
                rows[cols[0]] = cols[1] if len(cols) > 1 else None
        return rows
    return {"installed": parse(listed), "pending": parse(updates) if updates is not None else None}


def apt_lists_age_seconds():
    """How old apt's package lists are (the 'available' data for deb apps is only as fresh as this)."""
    newest = 0.0
    try:
        for f in Path("/var/lib/apt/lists").glob("*_Packages*"):
            newest = max(newest, f.stat().st_mtime)
    except OSError:
        return None
    return None if not newest else max(0.0, time.time() - newest)


# --------------------------------------------------------------------------- commands

def update_command(origin: dict):
    """(argv, shown_text, needs_root) for updating this origin, or (None, None, False)."""
    pkg = origin.get("package")
    if not pkg or not PKG_RE.fullmatch(pkg):
        return None, None, False
    t = origin["type"]
    if t == "snap":
        return ["snap", "refresh", pkg], f"sudo snap refresh {pkg}", True
    if t == "deb":
        return ["apt-get", "install", "--only-upgrade", "-y", pkg], f"sudo apt install --only-upgrade {pkg}", True
    if t == "flatpak":
        return ["flatpak", "update", "-y", pkg], f"flatpak update {pkg}", False
    return None, None, False


# --------------------------------------------------------------------------- the check

def check(apps, force=False) -> dict:
    """id -> update entry for these apps. `ok` means "known to be up to date"."""
    now = time.time()
    org = origins(apps)
    kinds = {o["type"] for o in org.values()}
    snap = _cached("snap", _snap_state, force) if "snap" in kinds else None
    flat = _cached("flatpak", _flatpak_state, force) if "flatpak" in kinds else None
    apt_up = _cached("apt", _apt_upgradable, force) if "deb" in kinds else None
    debs = _installed_debs([o["package"] for o in org.values() if o["type"] == "deb"]) if "deb" in kinds else {}
    lists_age = apt_lists_age_seconds() if "deb" in kinds else None

    out = {}
    for a in apps:
        o = org[a["id"]]
        _, text, _root = update_command(o)
        installed = available = None
        flag = None
        note = ""
        if o["type"] == "snap":
            if snap is None:
                note = "could not read snap data"
            else:
                installed = snap["installed"].get(o["package"])
                if snap["pending"] is None:
                    note = "could not check for snap updates (offline?)"
                else:
                    flag = o["package"] in snap["pending"]
                    available = snap["pending"].get(o["package"])
        elif o["type"] == "flatpak":
            if flat is None:
                note = "could not read flatpak data"
            else:
                installed = flat["installed"].get(o["package"])
                if flat["pending"] is None:
                    note = "could not check for flatpak updates (offline?)"
                else:
                    flag = o["package"] in flat["pending"]
                    available = flat["pending"].get(o["package"])
        elif o["type"] == "deb":
            installed = debs.get(o["package"])
            if apt_up is None:
                note = "could not read apt data"
            else:
                flag = o["package"] in apt_up
                if flag:
                    available = apt_up[o["package"]]["available"]
        else:
            note = "installed manually: no update source known (add a GitHub link in Details)"
        error = note
        if flag:
            same = installed and available and installed == available
            error = "update available (a newer build of the same version)" if same else "update available"
        out[a["id"]] = {
            "ok": flag is False, "output": "", "error": error, "cmd": text,
            "source": o["type"], "package": o["package"], "installed": installed, "available": available,
            "update_available": flag, "checked_at": now, "at": now,
            "lists_age_seconds": lists_age if o["type"] == "deb" else None,
        }
    return out
