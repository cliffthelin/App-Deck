"""Reading what is installed: desktop entries (apps) and enabled systemd services.

Pure scanning: no state, no database. server.py calls scan_apps(app_dirs) / scan_services() and caches the results.
"""

import os
import re
import subprocess
from pathlib import Path

import drives

DESKTOP_KEYS = {
    "Name", "Exec", "Categories", "Comment", "NoDisplay", "Hidden", "Type", "Icon",
    "Terminal", "SingleInstance", "MimeType", "Actions", "StartupWMClass", "TryExec", "Path", "Keywords", "GenericName",
}

# Concept words only (no product names): the group is decided by what an app says it is. Apps that say nothing useful stay
# undetermined and are handed to the assistant's suggestion step (associate.py), never guessed here.
AI_KEYS = (
    "ai", "llm", "llms", "embedding", "embeddings", "inference", "neural", "chatbot", "generative",
    "machine learning", "language model", "language models",
)
# The standard freedesktop categories for the same idea.
AI_CATEGORIES = {"artificialintelligence", "machinelearning"}
# Match at a word start; short keys ("ai", "llm") must be whole words so
# "Mail" or "Paint" are not filed under AI.
AI_RE = re.compile(r"\b(?:" + "|".join(re.escape(k) + r"\b" for k in AI_KEYS) + r")\b")

EMOJI_CHOICES = [
    "🦙", "🗄️", "🐳", "☸️", "🌐", "💻", "🖥️", "🎵", "🎬", "🎨", "🖌️",
    "🖼️", "📝", "💬", "📒", "🚀", "🔧", "🧠", "🐍", "⚙️", "🔑", "📦", "🎮", "🧪", "🗺️",
]


def default_app_dirs():
    """Where desktop entries live on this computer, lowest priority first (a later folder's file replaces an earlier one's).

    The freedesktop rule: $XDG_DATA_DIRS (first listed wins) then $XDG_DATA_HOME. Snap and Flatpak export their entries to
    fixed places that a service started outside a login session may not have in its environment, so those are added too.
    """
    home = Path.home()
    data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    system = [Path(p) for p in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if p.startswith("/")]
    exports = [Path("/var/lib/snapd/desktop"), Path("/var/lib/flatpak/exports/share"), home / ".local/share/flatpak/exports/share"]
    ordered, seen = [], set()
    for base in [*reversed(system), *exports, data_home]:
        d = base / "applications"
        if d not in seen:
            seen.add(d)
            ordered.append(d)
    return ordered


def clean_exec(exec_str: str) -> str:
    s = exec_str or ""
    s = re.sub(r"%%|%[A-Za-z]", lambda m: "%" if m.group(0) == "%%" else "", s)     # %% is a literal percent sign
    return s.strip()


def parse_desktop(path: Path):
    data = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped[0] in "#;":
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            in_section = stripped[1:-1].strip().lower() == "desktop entry"
            continue
        if in_section and "=" in stripped:
            key, val = stripped.split("=", 1)
            key = key.strip()
            if key in DESKTOP_KEYS:
                data[key] = val.strip()
    if data.get("Type", "Application").lower() != "application":
        return None
    if data.get("NoDisplay", "").lower() == "true" or data.get("Hidden", "").lower() == "true":
        return None
    exec_str = clean_exec(data.get("Exec", ""))
    if not exec_str:
        return None
    cats_raw = data.get("Categories") or ""
    cats = [c.strip() for c in cats_raw.split(";") if c and c.strip()]
    lowered = f"{data.get('Name') or path.stem} {data.get('Comment') or ''} {exec_str}".lower()
    if AI_RE.search(lowered) or {c.lower() for c in cats} & AI_CATEGORIES:
        category = "AI & Machine Learning"
    elif cats:
        category = cats[0].strip().title() or "Other"
    else:
        category = "Other"
    return {
        "id": path.stem,
        "name": data.get("Name") or path.stem,
        "comment": data.get("Comment") or "",
        "exec": exec_str,
        "categories": cats,
        "category": category,
        "icon": data.get("Icon") or "",
        "wm_class": data.get("StartupWMClass") or "",
        "try_exec": data.get("TryExec") or "",
        "workdir": data.get("Path") or "",
        "desktop_file": str(path),
        "keywords": data.get("Keywords") or "",
        "generic_name": data.get("GenericName") or "",
    }


def scan_apps(app_dirs):
    apps = []
    seen = set()
    # app_dirs run from lowest to highest priority: a desktop file of the same name in a later directory
    # replaces the earlier one (XDG desktop-file-id rule), e.g. ~/.local/share/applications over /usr/share.
    later_names = []
    shadowed = set()
    for d in reversed(app_dirs):
        later_names.append(set(shadowed))
        if d.is_dir():
            shadowed.update(p.name for p in d.glob("*.desktop"))
    later_names.reverse()
    for d, overridden in zip(app_dirs, later_names):
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.desktop")):
            if p.name in overridden:
                continue
            info = parse_desktop(p)
            if not info:
                continue
            key = (info["exec"].lower(), info["name"].lower())
            if key in seen:
                continue
            seen.add(key)
            apps.append(info)
    return drives.annotate(apps)  # adds target / exists / missing_reason / drive


def scan_services():
    services = []
    try:
        proc = subprocess.run(
            ["systemctl", "list-unit-files", "--type=service", "--state=enabled"],
            capture_output=True, text=True, timeout=30,
        )
        out = proc.stdout or ""
    except Exception:
        return services
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        unit = parts[0]
        state = parts[1].lower()
        if not unit.endswith(".service") or state != "enabled":
            continue
        services.append({
            "id": unit,
            "name": unit,
            "comment": "systemd service",
            "exec": f"systemctl start {unit}",
            "kind": "service",
            "category": "Services",
        })
    return services
