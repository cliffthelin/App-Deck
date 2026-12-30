"""App details ("what is this, where does it come from"), tier 1: local sources only.

Sources, in order of trust (each field remembers where it came from):
  snap      `snap info NAME`
  flatpak   `flatpak info APPID` + the app's own AppStream metainfo
  deb       `dpkg-query -s PKG` (+ `apt-cache policy PKG` for the repository) + /usr/share/metainfo
  service   `systemctl show UNIT` (+ the package that owns the unit file)
  manual    the .desktop file only (AppImage, ~/.local installs ...)
No network, no API keys. Nothing here is invented: a field we could not read is None.
Every command is read-only. The cache (details-cache.json) lives in the data dir.
"""

import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse

CACHE_TTL_SECONDS = 7 * 24 * 3600
CMD_TIMEOUT = 15
MAX_XML_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 6000

METAINFO_DIRS = (Path("/usr/share/metainfo"), Path("/usr/share/appdata"))
FLATPAK_ROOTS = (Path("/var/lib/flatpak"), Path.home() / ".local/share/flatpak")

_metainfo_index = {"built": 0.0, "by_desktop_id": {}}


def _run(argv):
    """stdout of a read-only command, or None if it failed / is not installed."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=CMD_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def https_url(value):
    """Return value if it is a plain https URL, else None (links in the page must be https only)."""
    if not isinstance(value, str) or len(value) > 500:
        return None
    parsed = urlparse(value.strip())
    return value.strip() if parsed.scheme == "https" and parsed.netloc and " " not in value.strip() else None


def _license(value):
    """AppStream uses 'LicenseRef-proprietary=https://...' for custom licences: show it readably."""
    if not value:
        return None
    m = re.match(r"^LicenseRef-([A-Za-z0-9.-]+)(?:=.*)?$", value)
    return f"{m.group(1)} (custom licence)" if m else value


def _person(value):
    """'Name <email>' -> 'Name' (the email adds nothing here)."""
    return re.sub(r"\s*<[^>]*>", "", value or "").strip() or None


def _clip(text):
    text = (text or "").strip()
    return text[:MAX_TEXT_CHARS] if text else None


# --------------------------------------------------------------------------- origin

def detect_origin(app: dict) -> dict:
    """Where the app came from: snap | flatpak | deb | manual (+ package name)."""
    exec_str = app.get("exec") or ""
    desktop = app.get("desktop_file") or ""
    m = re.search(r"/snap/bin/([A-Za-z0-9_.-]+)", exec_str) or re.search(r"/snap/([A-Za-z0-9_.-]+)/", exec_str)
    if m:
        return {"type": "snap", "package": m.group(1)}
    if desktop.startswith("/var/lib/snapd/desktop/applications/"):
        return {"type": "snap", "package": Path(desktop).stem.split("_")[0]}
    if app.get("target_kind") == "flatpak" and app.get("target_name"):
        return {"type": "flatpak", "package": app["target_name"]}
    fm = re.search(r"flatpak\s+run\s+(?:--?\S+\s+)*([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+)", exec_str)
    if fm:
        return {"type": "flatpak", "package": fm.group(1)}
    for path in (desktop, app.get("target") or ""):
        pkg = _dpkg_owner(path)
        if pkg:
            return {"type": "deb", "package": pkg}
    return {"type": "manual", "package": None}


def _dpkg_owner(path: str):
    if not path or not path.startswith("/usr/"):
        return None
    out = _run(["dpkg", "-S", path])
    if not out:
        return None
    first = out.splitlines()[0]
    pkg = first.split(":")[0].split(",")[0].strip()
    return pkg or None


# --------------------------------------------------------------------------- AppStream

def _lang_ok(el):
    lang = el.get("{http://www.w3.org/XML/1998/namespace}lang")
    return lang is None or lang.lower().startswith("en")


def _first_text(root, tag):
    for el in root.findall(tag):
        if _lang_ok(el) and (el.text or "").strip():
            return el.text.strip()
    return None


def parse_appstream(xml_text: str) -> dict:
    """summary / description / homepage / license / developer / version from an AppStream component."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    comp = root if root.tag == "component" else (root.find("component") or root)
    desc = None
    for d in comp.findall("description"):
        if not _lang_ok(d):
            continue
        parts = []
        for child in d:
            if child.tag == "p" and "".join(child.itertext()).strip():
                parts.append(" ".join("".join(child.itertext()).split()))
            elif child.tag in ("ul", "ol"):
                parts.extend("• " + " ".join("".join(li.itertext()).split()) for li in child.findall("li"))
        desc = "\n\n".join(parts) or None
        if desc:
            break
    homepage = next((u.text.strip() for u in comp.findall("url") if u.get("type") == "homepage" and u.text), None)
    dev = comp.find("developer")
    developer = _first_text(dev, "name") if dev is not None else _first_text(comp, "developer_name")
    release = comp.find("releases/release")
    return {
        "name": _first_text(comp, "name"),
        "summary": _first_text(comp, "summary"),
        "description": _clip(desc),
        "homepage": https_url(homepage),
        "license": _license(_first_text(comp, "project_license")),
        "publisher": developer,
        "version": release.get("version") if release is not None else None,
    }


def _read_xml(path: Path):
    try:
        if path.stat().st_size > MAX_XML_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _build_metainfo_index():
    """desktop-id -> metainfo file, for system-installed (deb) apps. Rebuilt at most every 10 minutes."""
    now = time.monotonic()
    if now - _metainfo_index["built"] < 600 and _metainfo_index["by_desktop_id"]:
        return _metainfo_index["by_desktop_id"]
    index = {}
    for d in METAINFO_DIRS:
        try:
            files = list(d.glob("*.xml"))
        except OSError:
            continue
        for f in files:
            text = _read_xml(f)
            if not text:
                continue
            for m in re.finditer(r'<launchable\s+type="desktop-id">([^<]+)</launchable>', text):
                index.setdefault(m.group(1).strip(), f)
            index.setdefault(f.stem.replace(".metainfo", "") + ".desktop", f)
    _metainfo_index.update({"built": now, "by_desktop_id": index})
    return index


def _flatpak_metainfo(appid: str):
    for root in FLATPAK_ROOTS:
        base = root / "app" / appid / "current" / "active" / "files" / "share" / "metainfo"
        for name in (f"{appid}.metainfo.xml", f"{appid}.appdata.xml"):
            text = _read_xml(base / name)
            if text:
                return text, str(base / name)
    return None, None


# --------------------------------------------------------------------------- per-source readers

def _snap_details(name: str):
    out = _run(["snap", "info", name])
    if not out:
        return {}, []
    fields, current, desc = {}, None, []
    for line in out.splitlines():
        m = re.match(r"^([A-Za-z][\w-]*):\s?(.*)$", line)
        if m:
            current = m.group(1)
            fields[current] = m.group(2).strip()
            if current == "description":
                desc = []
        elif current == "description" and line.startswith("  "):
            desc.append(line.strip())
    description = " ".join(desc).replace("  ", " ") if desc else None
    installed = fields.get("installed", "")
    version = installed.split()[0] if installed else None
    store = https_url(fields.get("store-url"))
    contact = https_url(fields.get("contact"))
    publisher = re.sub(r"[*✓✪]+$", "", fields.get("publisher", "")).strip() or None
    sources = [{"label": f"snap info {name}", "url": store, "tier": 1}]
    return {
        "summary": fields.get("summary"), "description": _clip(description), "publisher": publisher,
        "license": None if fields.get("license") in (None, "", "unset") else fields["license"],
        "installed_version": version, "homepage": store, "contact": contact,
        "download_url": store,
    }, sources


def _flatpak_details(appid: str):
    sources, details = [], {}
    out = _run(["flatpak", "info", appid])
    if out:
        lines = out.splitlines()
        title = lines[0].strip() if lines else ""
        fields = {}
        for ln in lines[1:]:
            m = re.match(r"^\s*([A-Za-z ]+):\s*(.*)$", ln)
            if m:
                fields[m.group(1).strip().lower()] = m.group(2).strip()
        details.update({"installed_version": fields.get("version"), "license": _license(fields.get("license")),
                        "summary": title.split(" - ", 1)[1] if " - " in title else None,
                        "remote": fields.get("origin")})
        sources.append({"label": f"flatpak info {appid}", "url": None, "tier": 1})
        if fields.get("origin") == "flathub":
            details["download_url"] = f"https://flathub.org/apps/{appid}"
    text, where = _flatpak_metainfo(appid)
    if text:
        meta = parse_appstream(text)
        for key in ("summary", "description", "homepage", "publisher", "license"):
            if meta.get(key) and not details.get(key):
                details[key] = meta[key]
        details["installed_version"] = details.get("installed_version") or meta.get("version")
        sources.append({"label": f"AppStream metadata ({where})", "url": None, "tier": 1})
    return details, sources


def _deb_details(pkg: str, desktop_file: str):
    details, sources = {}, []
    out = _run(["dpkg-query", "-s", pkg])
    if out:
        fields, current = {}, None
        for line in out.splitlines():
            m = re.match(r"^([A-Za-z][\w-]*):\s?(.*)$", line)
            if m:
                current = m.group(1)
                fields[current] = m.group(2)
            elif current and line.startswith(" "):
                fields[current] += "\n" + (line.strip() if line.strip() != "." else "")
        desc = fields.get("Description", "")
        summary, _, body = desc.partition("\n")
        details.update({
            "summary": summary.strip() or None, "description": _clip(" ".join(body.split())) if body.strip() else None,
            "homepage": https_url(fields.get("Homepage")), "installed_version": fields.get("Version"),
            "publisher": _person(fields.get("Maintainer")),
            "size": f"{int(fields['Installed-Size']) / 1024:.1f} MB" if fields.get("Installed-Size", "").isdigit() else None,
        })
        sources.append({"label": f"dpkg-query -s {pkg}", "url": details.get("homepage"), "tier": 1})
    policy = _run(["apt-cache", "policy", pkg])
    if policy:
        m = re.search(r"\*\*\*\s+\S+\s+\d+\n\s+\d+\s+(\S+)\s+(\S+)", policy)
        if m and m.group(1).startswith("http"):
            details["repository"] = f"{m.group(1)} {m.group(2)}".strip()
            sources.append({"label": f"apt-cache policy {pkg}", "url": None, "tier": 1})
    idx = _build_metainfo_index().get(Path(desktop_file).name) if desktop_file else None
    text = _read_xml(idx) if idx else None
    if text:
        meta = parse_appstream(text)
        for key in ("description", "homepage", "license"):
            if meta.get(key) and not details.get(key):
                details[key] = meta[key]
        if meta.get("summary") and not details.get("summary"):
            details["summary"] = meta["summary"]
        sources.append({"label": f"AppStream metadata ({idx})", "url": None, "tier": 1})
    return details, sources


def _service_details(unit: str):
    out = _run(["systemctl", "show", unit, "-p", "Description", "-p", "FragmentPath", "-p", "Documentation",
                "-p", "UnitFileState", "-p", "ActiveState"])
    if not out:
        return {}, [], None
    fields = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
    docs = [d for d in fields.get("Documentation", "").split() if d.startswith("https://")]
    details = {"summary": fields.get("Description") or None, "homepage": https_url(docs[0]) if docs else None}
    return details, [{"label": f"systemctl show {unit}", "url": None, "tier": 1}], fields.get("FragmentPath")


# --------------------------------------------------------------------------- public API

def build_details(app: dict, kind: str = "app", user_homepage=None) -> dict:
    """Everything we can read locally about this app/service. Missing fields are None."""
    origin = detect_origin(app) if kind == "app" else {"type": "service", "package": None}
    details, sources = {}, []
    if kind == "service":
        details, sources, fragment = _service_details(app["id"])
        pkg = _dpkg_owner(fragment or "")
        if pkg:
            origin["package"] = pkg
            more, more_sources = _deb_details(pkg, "")
            for k, v in more.items():
                details.setdefault(k, v)
            details["description"] = details.get("description") or more.get("description")
            sources += more_sources
    elif origin["type"] == "snap":
        details, sources = _snap_details(origin["package"])
    elif origin["type"] == "flatpak":
        details, sources = _flatpak_details(origin["package"])
    elif origin["type"] == "deb":
        details, sources = _deb_details(origin["package"], app.get("desktop_file") or "")
    comment = (app.get("comment") or "").strip()
    if not details.get("summary") and comment:
        details["summary"] = comment
        sources.append({"label": "the app's .desktop entry (Comment=)", "url": None, "tier": 1})
    if origin["type"] == "manual":
        sources.append({"label": f"desktop entry {app.get('desktop_file') or ''}".strip(), "url": None, "tier": 1})
    homepage = https_url(user_homepage) or details.get("homepage")
    if user_homepage and https_url(user_homepage):
        sources.append({"label": "homepage set by you", "url": https_url(user_homepage), "tier": 1})
    return {
        "summary": details.get("summary"), "description": details.get("description"), "homepage": homepage,
        "license": details.get("license"), "publisher": details.get("publisher"),
        "installed_version": details.get("installed_version"), "size": details.get("size"),
        "repository": details.get("repository"), "download_url": details.get("download_url") or homepage,
        "contact": details.get("contact"),
        "origin": {**origin, "remote": details.get("remote")},
        "user_homepage": https_url(user_homepage),
        "sources": sources, "fetched_at": time.time(),
    }


def fresh(entry) -> bool:
    return bool(entry) and time.time() - entry.get("fetched_at", 0) < CACHE_TTL_SECONDS
