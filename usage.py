"""Launch log and the "frequently opened" list built from its summary.

The data lives in launcher.sqlite (see db.py):
  launch_events   one row each time an app is powered on (from the launcher, or noticed running by itself)
  launch_summary  one row per app, kept up to date on every insert: how many times it was opened and when last

The frequent list ranks apps by how often they were opened in the last 60 days, then all time, and
shows only apps that still exist. While the launcher has little history of its own, the remaining
slots are filled from GNOME Shell's own usage scores (~/.local/share/gnome-shell/application_state),
read-only and clearly marked as imported.
"""

import sqlite3
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import db

DEDUPE_SECONDS = 60            # a launch and the "it is running now" detection are one open, not two
RECENT_DAYS = 60
KEEP_DAYS = 400
GNOME_STATE = Path.home() / ".local/share/gnome-shell/application_state"
MAX_XML_BYTES = 512 * 1024


def record(data_dir, app_id: str, kind: str, trigger: str, ts=None) -> bool:
    """Log one power-on. Returns False when it was a duplicate of a very recent open. Never raises."""
    if not app_id or kind not in ("app", "service"):
        return False
    ts = time.time() if ts is None else float(ts)
    try:
        with db.get(data_dir).tx() as con:
            dup = con.execute("SELECT 1 FROM launch_events WHERE app_id = ? AND ts > ? AND ts <= ? LIMIT 1",
                              (app_id, ts - DEDUPE_SECONDS, ts + DEDUPE_SECONDS)).fetchone()
            if dup:
                return False
            con.execute("INSERT INTO launch_events (ts, app_id, kind, trigger) VALUES (?, ?, ?, ?)", (ts, app_id, kind, trigger))
            con.execute("""INSERT INTO launch_summary (app_id, kind, opens, last_open) VALUES (?, ?, 1, ?)
                           ON CONFLICT(app_id) DO UPDATE SET opens = opens + 1,
                               last_open = MAX(last_open, excluded.last_open), kind = excluded.kind""", (app_id, kind, ts))
            con.execute("DELETE FROM launch_events WHERE ts < ?", (ts - KEEP_DAYS * 86400,))
        return True
    except sqlite3.Error as exc:
        print(f"[usage] could not record {app_id}: {exc}", flush=True)
        return False


def _gnome_scores(path: Path):
    """app id -> score from GNOME Shell's usage file (empty if absent/unreadable)."""
    try:
        if path.stat().st_size > MAX_XML_BYTES:
            return {}
        root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ET.ParseError):
        return {}
    scores = {}
    for el in root.iter("application"):
        ident = (el.get("id") or "").removesuffix(".desktop")
        try:
            score = float(el.get("score") or 0)
        except ValueError:
            continue
        if ident and score > 0:
            scores[ident] = score
    return scores


def frequent(data_dir, known: dict, limit: int = 10, gnome_path: Path = GNOME_STATE, now=None) -> list:
    """Most frequently opened apps that still exist. `known` maps id -> kind for what may be shown."""
    limit = max(1, min(int(limit), 30))
    now = time.time() if now is None else now
    items, seen = [], set()
    try:
        rows = db.get(data_dir).query("""
            SELECT s.app_id, s.kind, s.opens, s.last_open,
                   (SELECT COUNT(*) FROM launch_events e WHERE e.app_id = s.app_id AND e.ts > ?) AS recent
            FROM launch_summary s ORDER BY recent DESC, s.opens DESC, s.last_open DESC""", (now - RECENT_DAYS * 86400,))
    except sqlite3.Error as exc:
        print(f"[usage] could not read the summary: {exc}", flush=True)
        rows = []
    for app_id, kind, opens, last_open, recent in rows:
        if app_id in known and len(items) < limit:
            items.append({"id": app_id, "kind": known[app_id], "opens": opens, "recent": recent,
                          "last_open": last_open, "source": "launcher"})
            seen.add(app_id)
    if len(items) < limit:
        for app_id, score in sorted(_gnome_scores(gnome_path).items(), key=lambda kv: -kv[1]):
            if app_id in known and known[app_id] == "app" and app_id not in seen:
                items.append({"id": app_id, "kind": "app", "opens": 0, "recent": 0, "last_open": None,
                              "source": "gnome", "score": round(score, 1)})
                seen.add(app_id)
                if len(items) >= limit:
                    break
    return items
