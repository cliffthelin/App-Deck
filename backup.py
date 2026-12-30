"""Export and import of everything you set up in AppDeck, as one JSON file.

What is in the file (all of it is yours, nothing is secret: API keys are never stored, only the NAME of an
environment variable):
  settings       poll interval, log-watch seconds, update schedule, assistant settings, where you left off ...
  process_match  how each app is recognised as running (only the apps you changed)
  icons          emoji you picked, and the images you uploaded (as base64)
  groups         groups you created, apps you moved, built-in groups you renamed
  links          the web page you saved for an app
  found          what AppDeck looked up: package/web details and the last update check per app

Not in it: assistant chats, the launch log and the warning/error history (they are history, not setup).

Importing is careful: the whole file is checked first, anything invalid is skipped and reported (never guessed at),
and the database changes happen in one transaction. By default an import MERGES into what you have; with
replace=True each section that is in the file replaces the same section here.
"""

import base64
import binascii
import json
import re
import time

import details
import icons
import settings_store
from db import _j, _unj

FORMAT = "appdeck-settings"
VERSION = 1
MAX_ITEMS = 5000
MAX_ENTRY_JSON = 200_000
SECTIONS = ("settings", "process_match", "icons", "groups", "links", "found")


def export_doc(store, data_dir) -> dict:
    settings = store.settings_all()
    process_match = settings.pop("process_match", {})
    overrides = store.icon_overrides()
    files = {}
    for app_id, entry in overrides.items():
        if isinstance(entry, dict):
            path = icons.override_file(data_dir, overrides, app_id)
            try:
                raw = path.read_bytes() if path else b""
            except OSError:
                raw = b""
            if raw and len(raw) <= icons.MAX_ICON_BYTES:
                files[app_id] = base64.b64encode(raw).decode("ascii")
    return {
        "format": FORMAT, "version": VERSION, "exported_at": time.time(),
        "settings": settings,
        "process_match": process_match,
        "icons": {"emoji": {k: v for k, v in overrides.items() if isinstance(v, str)}, "files": files},
        "groups": {
            "custom": [{"name": n, "position": p} for n, p in store.query("SELECT name, position FROM groups ORDER BY position, name")],
            "moved": dict(store.query("SELECT app_id, group_name FROM app_groups")),
            "renamed": dict(store.query("SELECT original, name FROM group_aliases")),
        },
        "links": dict(store.query("SELECT app_id, homepage FROM details_overrides")),
        "found": {
            "details": [{"key": k, "fetched_at": t, "data": _unj(d, {})}
                        for k, d, t in store.query("SELECT cache_key, data, fetched_at FROM details_cache")],
            "updates": [{"app_id": a, "checked_at": t, "data": _unj(d, {})}
                        for a, d, t in store.query("SELECT app_id, data, checked_at FROM update_state")],
        },
    }


# --------------------------------------------------------------------------- checking a file

def _id(value):
    return isinstance(value, str) and 0 < len(value) <= 300 and not re.search(r"[\x00-\x1f]", value)


def _group_name(value):
    import groups
    try:
        return groups.clean_name(value)
    except groups.GroupError:
        return None


def _small_dict(value):
    return isinstance(value, dict) and len(_j(value)) <= MAX_ENTRY_JSON


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value else None


def check_doc(doc) -> tuple:
    """(clean, notes). `clean` holds only what is valid; `notes` says what was skipped and why."""
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError("this is not an AppDeck settings file")
    if not isinstance(doc.get("version"), int) or doc["version"] > VERSION:
        raise ValueError("this file was made by a newer AppDeck; update AppDeck first")
    notes, clean = [], {}

    if "settings" in doc:
        sec = doc["settings"]
        if not isinstance(sec, dict):
            raise ValueError("'settings' must be an object")
        ok = {}
        for key, value in sec.items():
            try:
                ok.update(settings_store.validate_settings({key: value}))
            except ValueError as exc:
                notes.append(f"setting {key!r} skipped: {exc}")
        ok.pop("process_match", None)
        clean["settings"] = ok

    if "process_match" in doc:
        if not isinstance(doc["process_match"], dict) or len(doc["process_match"]) > MAX_ITEMS:
            raise ValueError("'process_match' must be an object")
        pm = settings_store._clean_process_match({a: s for a, s in doc["process_match"].items() if _id(a) and isinstance(s, dict)})
        clean["process_match"] = {a: s for a, s in pm.items() if s and (s["names"] or s["cmdline_contains"] or s["untracked"])}

    if "icons" in doc:
        sec = doc["icons"]
        if not isinstance(sec, dict):
            raise ValueError("'icons' must be an object")
        emoji, files = {}, {}
        for a, v in (sec.get("emoji") or {}).items() if isinstance(sec.get("emoji"), dict) else []:
            if _id(a) and isinstance(v, str) and 0 < len(v) <= 200:
                emoji[a] = v
            else:
                notes.append(f"emoji icon for {str(a)[:40]!r} skipped")
        for a, b64 in (sec.get("files") or {}).items() if isinstance(sec.get("files"), dict) else []:
            if _id(a) and isinstance(b64, str) and len(b64) <= (icons.MAX_ICON_BYTES * 4) // 3 + 8:
                files[a] = b64
            else:
                notes.append(f"uploaded icon for {str(a)[:40]!r} skipped")
        if len(emoji) + len(files) > MAX_ITEMS:
            raise ValueError("too many icons")
        clean["icons"] = {"emoji": emoji, "files": files}

    if "groups" in doc:
        sec = doc["groups"]
        if not isinstance(sec, dict):
            raise ValueError("'groups' must be an object")
        custom, moved, renamed = [], {}, {}
        for item in sec.get("custom") or []:
            name = _group_name(item.get("name")) if isinstance(item, dict) else None
            pos = _number(item.get("position")) if isinstance(item, dict) else None
            if name:
                custom.append((name, int(pos) if pos is not None else len(custom) + 1))
            else:
                notes.append("a group with an unusable name was skipped")
        for a, g in (sec.get("moved") or {}).items() if isinstance(sec.get("moved"), dict) else []:
            name = _group_name(g)
            if _id(a) and name:
                moved[a] = name
        for o, n in (sec.get("renamed") or {}).items() if isinstance(sec.get("renamed"), dict) else []:
            name = _group_name(n)
            if _id(o) and name:
                renamed[o] = name
        if len(custom) + len(moved) + len(renamed) > MAX_ITEMS:
            raise ValueError("too many groups")
        clean["groups"] = {"custom": custom, "moved": moved, "renamed": renamed}

    if "links" in doc:
        if not isinstance(doc["links"], dict) or len(doc["links"]) > MAX_ITEMS:
            raise ValueError("'links' must be an object")
        links = {}
        for a, url in doc["links"].items():
            if _id(a) and details.https_url(url):
                links[a] = url.strip()
            else:
                notes.append(f"saved link for {str(a)[:40]!r} skipped (https only)")
        clean["links"] = links

    if "found" in doc:
        sec = doc["found"]
        if not isinstance(sec, dict):
            raise ValueError("'found' must be an object")
        det, upd = [], []
        for item in sec.get("details") or []:
            if isinstance(item, dict) and isinstance(item.get("key"), str) and 0 < len(item["key"]) <= 400 \
                    and _small_dict(item.get("data")) and _number(item.get("fetched_at")) is not None:
                det.append((item["key"], item["data"], float(item["fetched_at"])))
        for item in sec.get("updates") or []:
            if isinstance(item, dict) and _id(item.get("app_id")) and _small_dict(item.get("data")):
                t = _number(item.get("checked_at"))
                upd.append((item["app_id"], item["data"], float(t) if t is not None else None))
        if len(det) + len(upd) > MAX_ITEMS * 2:
            raise ValueError("too many lookups")
        clean["found"] = {"details": det, "updates": upd}
    return clean, notes


# --------------------------------------------------------------------------- applying it

def import_doc(store, data_dir, doc, replace: bool = False) -> dict:
    clean, notes = check_doc(doc)
    counts = {}

    uploaded = {}
    if "icons" in clean:
        if replace:
            for app_id, entry in store.icon_overrides().items():
                if isinstance(entry, dict):
                    icons.remove_upload(data_dir, app_id)
        for app_id, b64 in clean["icons"]["files"].items():
            try:
                uploaded[app_id] = icons.store_upload(data_dir, app_id, b64)
            except ValueError as exc:
                notes.append(f"uploaded icon for {app_id[:40]!r} skipped: {exc}")

    with store.tx() as con:
        if "settings" in clean:
            if replace:
                con.execute("DELETE FROM settings")
            for key, value in clean["settings"].items():
                con.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (key, _j(value)))
            counts["settings"] = len(clean["settings"])

        if "process_match" in clean:
            if replace:
                con.execute("DELETE FROM process_match")
            for a, s in clean["process_match"].items():
                con.execute("""INSERT INTO process_match (app_id, names, cmdline_contains, untracked) VALUES (?, ?, ?, ?)
                               ON CONFLICT(app_id) DO UPDATE SET names = excluded.names,
                                   cmdline_contains = excluded.cmdline_contains, untracked = excluded.untracked""",
                            (a, _j(s["names"]), _j(s["cmdline_contains"]), 1 if s["untracked"] else 0))
            counts["process_match"] = len(clean["process_match"])

        if "icons" in clean:
            if replace:
                con.execute("DELETE FROM icon_overrides")
            rows = [(a, "emoji", v) for a, v in clean["icons"]["emoji"].items() if a not in uploaded]
            rows += [(a, "file", e["name"]) for a, e in uploaded.items()]
            for a, kind, value in rows:
                con.execute("""INSERT INTO icon_overrides (app_id, kind, value) VALUES (?, ?, ?)
                               ON CONFLICT(app_id) DO UPDATE SET kind = excluded.kind, value = excluded.value""", (a, kind, value))
            counts["icons"] = len(rows)

        if "groups" in clean:
            g = clean["groups"]
            if replace:
                for table in ("groups", "app_groups", "group_aliases"):
                    con.execute(f"DELETE FROM {table}")
            now = time.time()
            for name, pos in g["custom"]:
                con.execute("INSERT INTO groups (name, position, created) VALUES (?, ?, ?) ON CONFLICT(name) DO UPDATE SET position = excluded.position",
                            (name, pos, now))
            for a, name in g["moved"].items():
                con.execute("INSERT INTO app_groups (app_id, group_name) VALUES (?, ?) ON CONFLICT(app_id) DO UPDATE SET group_name = excluded.group_name",
                            (a, name))
                con.execute("INSERT OR IGNORE INTO groups (name, position, created) VALUES (?, (SELECT COALESCE(MAX(position), 0) + 1 FROM groups), ?)",
                            (name, now))
            for o, name in g["renamed"].items():
                con.execute("INSERT INTO group_aliases (original, name) VALUES (?, ?) ON CONFLICT(original) DO UPDATE SET name = excluded.name", (o, name))
            counts["groups"] = len(g["custom"]) + len(g["moved"]) + len(g["renamed"])

        if "links" in clean:
            if replace:
                con.execute("DELETE FROM details_overrides")
            for a, url in clean["links"].items():
                con.execute("INSERT INTO details_overrides (app_id, homepage) VALUES (?, ?) ON CONFLICT(app_id) DO UPDATE SET homepage = excluded.homepage",
                            (a, url))
            counts["links"] = len(clean["links"])

        if "found" in clean:
            if replace:
                con.execute("DELETE FROM details_cache")
                con.execute("DELETE FROM update_state")
            for key, data, fetched in clean["found"]["details"]:
                con.execute("INSERT INTO details_cache (cache_key, data, fetched_at) VALUES (?, ?, ?) "
                            "ON CONFLICT(cache_key) DO UPDATE SET data = excluded.data, fetched_at = excluded.fetched_at", (key, _j(data), fetched))
            for a, data, checked in clean["found"]["updates"]:
                con.execute("INSERT INTO update_state (app_id, data, checked_at) VALUES (?, ?, ?) "
                            "ON CONFLICT(app_id) DO UPDATE SET data = excluded.data, checked_at = excluded.checked_at", (a, _j(data), checked))
            counts["found"] = len(clean["found"]["details"]) + len(clean["found"]["updates"])
    return {"ok": True, "mode": "replace" if replace else "merge", "imported": counts, "notes": notes[:50]}
