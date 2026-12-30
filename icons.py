"""App icons: find the real icon file for each app, and let the user replace it.

Resolution order for an app's icon:
  1. the user's override  (an emoji, or an uploaded image kept in <data dir>/icons/)
  2. the .desktop file's Icon=  (an absolute path, or a name looked up in the icon themes)
  3. nothing: the page falls back to an emoji tile

Only small PNG/JPEG/WebP/SVG files are ever served, and the type is checked from the file's
own bytes (never from its name). SVGs are served with a locked-down Content-Security-Policy
and are only ever shown through <img>, where scripts do not run.
"""

import base64
import binascii
import os
import re
import time
from pathlib import Path

MAX_ICON_BYTES = 512 * 1024
MAX_UPLOAD_JSON_BYTES = 800 * 1024        # base64 of 512 KB plus the JSON wrapper
EXTENSIONS = ("svg", "png", "webp", "jpg", "jpeg")
SIZES = ("scalable", "512x512", "256x256", "192x192", "128x128", "96x96", "64x64", "48x48", "32x32")
ICON_BASES = (
    Path.home() / ".local/share/icons",
    Path("/usr/share/icons"),
    Path("/var/lib/snapd/desktop/icons"),
    Path("/var/lib/flatpak/exports/share/icons"),
    Path.home() / ".local/share/flatpak/exports/share/icons",
)
PIXMAP_DIRS = (Path("/usr/share/pixmaps"), Path("/usr/share/icons"))
SVG_BAD = re.compile(rb"<script|javascript:|<foreignObject|\son\w+\s*=", re.IGNORECASE)

CONTENT_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp", "svg": "image/svg+xml"}
FILE_EXT = {"png": "png", "jpeg": "jpg", "webp": "webp", "svg": "svg"}

_resolved = {}   # icon name -> (when, path|None)


def sniff(data: bytes):
    """Image type from the file's own bytes: png | jpeg | webp | svg | None (also None for unsafe SVG)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if (head.startswith(b"<?xml") or head.startswith(b"<svg") or head.startswith(b"<!--") or head.startswith(b"<!DOCTYPE svg")) \
            and b"<svg" in data[:8192]:
        return None if SVG_BAD.search(data) else "svg"
    return None


def _theme_dirs():
    for base in ICON_BASES:
        try:
            themes = sorted((d for d in base.iterdir() if d.is_dir()), key=lambda d: (d.name != "hicolor", d.name))
        except OSError:
            continue
        yield from themes


def _lookup_name(name: str):
    """Best file for a theme icon name: scalable SVG first, then the largest raster."""
    candidates = []
    for theme in _theme_dirs():
        for size in SIZES:
            for ext in EXTENSIONS:
                candidates.append(theme / size / "apps" / f"{name}.{ext}")
                candidates.append(theme / "apps" / size / f"{name}.{ext}")
    for d in PIXMAP_DIRS:
        for ext in EXTENSIONS:
            candidates.append(d / f"{name}.{ext}")
    for c in candidates:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None


def _usable(path: Path):
    """Path if it is a small, genuine image file; else None."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_ICON_BYTES:
            return None
        with open(path, "rb") as f:
            kind = sniff(f.read(MAX_ICON_BYTES + 1))
    except OSError:
        return None
    return path if kind else None


def resolve_desktop_icon(icon: str):
    """Real file for a desktop entry's Icon= value, or None."""
    if not icon:
        return None
    if os.path.isabs(icon):
        return _usable(Path(icon))
    hit = _resolved.get(icon)
    if hit and time.monotonic() - hit[0] < 600:
        return hit[1]
    stem = re.sub(r"\.(png|svg|xpm|jpg|jpeg|webp)$", "", icon)
    found = _lookup_name(stem)
    found = _usable(found) if found else None
    _resolved[icon] = (time.monotonic(), found)
    return found


# --------------------------------------------------------------------------- overrides

def icons_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "icons"


def _safe_name(app_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", app_id or "")[:120].lstrip(".") or "app"


def override_file(data_dir: Path, overrides: dict, app_id: str):
    """Path of the user's uploaded image for this app, if any."""
    entry = overrides.get(app_id)
    if isinstance(entry, dict) and entry.get("type") == "file":
        p = icons_dir(data_dir) / os.path.basename(entry.get("name", ""))
        return _usable(p)
    return None


def emoji_overrides(overrides: dict) -> dict:
    """Only the emoji overrides (what the page shows as text)."""
    return {k: v for k, v in overrides.items() if isinstance(v, str) and v}


def file_override_ids(overrides: dict):
    return sorted(k for k, v in overrides.items() if isinstance(v, dict) and v.get("type") == "file")


def decorate(apps, overrides: dict, data_dir: Path):
    """Copies of the apps whose `icon` field means: "an image is available at /api/icon/<id>"."""
    out = []
    for a in apps:
        o = overrides.get(a["id"])
        if isinstance(o, dict) and o.get("type") == "file" and override_file(data_dir, overrides, a["id"]):
            icon = "override"
        elif isinstance(o, str) and o:
            icon = ""                         # an emoji override wins: the page shows the emoji
        else:
            icon = a.get("icon") if resolve_desktop_icon(a.get("icon", "")) else ""
        out.append({**a, "icon": icon, "icon_source": a.get("icon", "")})
    return out


def icon_for(app: dict, overrides: dict, data_dir: Path):
    """File to serve for this app (override first, then the desktop entry's icon), or None."""
    o = overrides.get(app["id"])
    if isinstance(o, str) and o:
        return None
    return override_file(data_dir, overrides, app["id"]) or resolve_desktop_icon(app.get("icon", ""))


def read_icon(path: Path):
    """(bytes, content_type) of an icon file, re-validated at serve time."""
    data = path.read_bytes()
    kind = sniff(data) if len(data) <= MAX_ICON_BYTES else None
    if not kind:
        raise ValueError("not a valid icon image")
    return data, CONTENT_TYPES[kind]


def store_upload(data_dir: Path, app_id: str, b64: str):
    """Validate and save an uploaded image. Returns the override entry. Raises ValueError."""
    if not isinstance(b64, str) or not b64:
        raise ValueError("no image data")
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("image data is not valid base64")
    if len(raw) > MAX_ICON_BYTES:
        raise ValueError(f"image is larger than {MAX_ICON_BYTES // 1024} KB")
    kind = sniff(raw)
    if not kind:
        raise ValueError("not a PNG, JPEG, WebP or (script-free) SVG image")
    d = icons_dir(data_dir)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = f"{_safe_name(app_id)}.{FILE_EXT[kind]}"
    _drop_uploads(d, app_id)                              # one image per app: drop a previous upload of another type
    fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    return {"type": "file", "name": name}


def _drop_uploads(d: Path, app_id: str):
    """Delete this app's uploaded image(s). Exact names only: a glob on "foo.*" would also match app "foo.bar"."""
    for ext in set(FILE_EXT.values()):
        try:
            (d / f"{_safe_name(app_id)}.{ext}").unlink()
        except OSError:
            pass


def remove_upload(data_dir: Path, app_id: str):
    _drop_uploads(icons_dir(data_dir), app_id)
