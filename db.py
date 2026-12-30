"""The launcher's single database: launcher.sqlite in the data directory.

Everything the launcher remembers lives here, in real tables:

  meta               migration markers and small counters
  settings           key -> JSON value (poll interval, log-watch seconds, extra log files, ...)
  process_match      per app: process names used to tell whether it is running
  icon_overrides     per app: an emoji, or the name of an uploaded image
  update_state       per app: the latest update check (and the last apply)
  details_cache      per app/kind: package-data and web lookups, with their fetch time
  details_overrides  per app: the homepage / GitHub link you saved
  runtime_state      what the launcher itself started (pid, when)
  launch_events      one row per power-on            (the launch log)
  launch_summary     opens + last open per app       (kept in step with the events)
  log_sessions       one row per log watch (what, when, counts)
  log_entries        the warnings/errors a watch kept
  groups             groups you created (kept even when empty)
  app_groups         an app you moved to another group
  group_aliases      a built-in category you renamed
  ai_chats, ai_messages  the assistant's conversations

The schema is versioned with PRAGMA user_version; add a migration function to MIGRATIONS and bump
nothing else. SQLite runs in WAL mode so the page's many small reads never block a write.
Connections come from a small pool: a call borrows one, uses it alone, and hands it back, so threads never use
one at the same time and a request does not pay for opening a new connection every time.
Old log sessions (and their entries) are pruned after LOG_KEEP_DAYS, at most once a day.
"""

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

DB_NAME = "launcher.sqlite"

_V1 = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS process_match (
    app_id TEXT PRIMARY KEY, names TEXT NOT NULL, cmdline_contains TEXT NOT NULL, untracked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS icon_overrides (app_id TEXT PRIMARY KEY, kind TEXT NOT NULL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS update_state (app_id TEXT PRIMARY KEY, data TEXT NOT NULL, checked_at REAL);
CREATE TABLE IF NOT EXISTS details_cache (cache_key TEXT PRIMARY KEY, data TEXT NOT NULL, fetched_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS details_overrides (app_id TEXT PRIMARY KEY, homepage TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runtime_state (
    app_id TEXT PRIMARY KEY, kind TEXT NOT NULL, pid INTEGER, started_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS launch_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, app_id TEXT NOT NULL, kind TEXT NOT NULL, trigger TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS launch_events_app_ts ON launch_events (app_id, ts);
CREATE TABLE IF NOT EXISTS launch_summary (
    app_id TEXT PRIMARY KEY, kind TEXT NOT NULL, opens INTEGER NOT NULL, last_open REAL NOT NULL);
CREATE TABLE IF NOT EXISTS log_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, session TEXT NOT NULL, trigger TEXT,
    started REAL NOT NULL, ended REAL, seconds INTEGER, errors INTEGER NOT NULL DEFAULT 0,
    warnings INTEGER NOT NULL DEFAULT 0, entries INTEGER NOT NULL DEFAULT 0, truncated INTEGER NOT NULL DEFAULT 0,
    cancelled INTEGER NOT NULL DEFAULT 0, terms TEXT, text_logs TEXT, sources TEXT, repeats TEXT,
    UNIQUE (app_id, session));
CREATE INDEX IF NOT EXISTS log_sessions_app ON log_sessions (app_id, started);
CREATE TABLE IF NOT EXISTS log_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, session TEXT NOT NULL, ts REAL NOT NULL,
    level TEXT NOT NULL, source TEXT, reason TEXT, message TEXT NOT NULL, key TEXT, extra TEXT);
CREATE INDEX IF NOT EXISTS log_entries_app ON log_entries (app_id, session, ts);
"""

_V2 = """
CREATE TABLE IF NOT EXISTS groups (name TEXT PRIMARY KEY, position INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS app_groups (app_id TEXT PRIMARY KEY, group_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS group_aliases (original TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ai_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
    ts REAL NOT NULL, meta TEXT);
CREATE INDEX IF NOT EXISTS ai_messages_chat ON ai_messages (chat_id, id);
"""

_V3 = """
CREATE INDEX IF NOT EXISTS log_sessions_app_ended ON log_sessions (app_id, ended);
CREATE INDEX IF NOT EXISTS log_sessions_started ON log_sessions (started);
"""

MIGRATIONS = [_V1, _V2, _V3]     # index i upgrades user_version i -> i+1. Keep each one safe to run twice.

LOG_KEEP_DAYS = 180              # watched-log history older than this is deleted
PRUNE_EVERY_SECONDS = 86400
POOL_MAX = 4
SCHEMA_VERSION = len(MIGRATIONS)

_stores = {}
_stores_lock = threading.Lock()


def _j(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _unj(text, default=None):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


class Store:
    """All reads and writes of launcher.sqlite for one data directory."""

    def __init__(self, data_dir):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / DB_NAME
        self._pool = []
        self._pool_lock = threading.Lock()
        if not self.path.exists():
            os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600))
        with self._raw() as con:
            con.execute("PRAGMA journal_mode=WAL")
            self._migrate(con)

    @staticmethod
    def _migrate(con):
        """Bring the schema up to date. Each step and its version bump are ONE transaction, so a crash can never
        leave a step applied but not recorded."""
        for i in range(con.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION):
            try:
                con.executescript(f"BEGIN IMMEDIATE;\n{MIGRATIONS[i]}\nPRAGMA user_version = {i + 1};\nCOMMIT;")
            except sqlite3.Error:
                if con.in_transaction:
                    con.rollback()
                raise

    # ---- connections
    def _connect(self):
        con = sqlite3.connect(self.path, timeout=10, check_same_thread=False)   # used by one thread at a time (see _raw)
        con.execute("PRAGMA busy_timeout = 10000")
        con.execute("PRAGMA synchronous = NORMAL")                                # safe in WAL mode, far fewer fsyncs
        return con

    @contextmanager
    def _raw(self):
        with self._pool_lock:
            con = self._pool.pop() if self._pool else None
        if con is None:
            con = self._connect()
        clean = False
        try:
            yield con
            clean = not con.in_transaction
        finally:
            if clean:
                with self._pool_lock:
                    if len(self._pool) < POOL_MAX:
                        self._pool.append(con)
                        return
            con.close()          # after an error (or when the pool is full) never reuse a connection in an unknown state

    @contextmanager
    def tx(self):
        """A connection inside one transaction (commits on success, rolls back on error)."""
        with self._raw() as con:
            try:
                yield con
                con.commit()
            except Exception:
                con.rollback()
                raise

    def query(self, sql, args=()):
        with self._raw() as con:
            return con.execute(sql, args).fetchall()

    # ---- meta
    def meta_get(self, key, default=None):
        rows = self.query("SELECT value FROM meta WHERE key = ?", (key,))
        return _unj(rows[0][0], default) if rows else default

    def meta_set(self, key, value):
        with self.tx() as con:
            con.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, _j(value)))

    # ---- settings (+ per-app process names)
    def settings_all(self) -> dict:
        out = {k: _unj(v) for k, v in self.query("SELECT key, value FROM settings")}
        out["process_match"] = {
            a: {"names": _unj(n, []), "cmdline_contains": _unj(c, []), "untracked": bool(u)}
            for a, n, c, u in self.query("SELECT app_id, names, cmdline_contains, untracked FROM process_match")}
        return out

    def settings_apply(self, clean: dict) -> dict:
        """Apply validated settings. Only the keys present change. process_match is MERGED app by app: an app named in it
        is updated, the others are left alone, and null (or an all-empty spec) forgets that app's override."""
        with self.tx() as con:
            for key, value in clean.items():
                if key == "process_match":
                    for a, s in value.items():
                        if s is None or not (s["names"] or s["cmdline_contains"] or s.get("untracked")):
                            con.execute("DELETE FROM process_match WHERE app_id = ?", (a,))
                        else:
                            con.execute("""INSERT INTO process_match (app_id, names, cmdline_contains, untracked) VALUES (?, ?, ?, ?)
                                           ON CONFLICT(app_id) DO UPDATE SET names = excluded.names,
                                               cmdline_contains = excluded.cmdline_contains, untracked = excluded.untracked""",
                                        (a, _j(s["names"]), _j(s["cmdline_contains"]), 1 if s.get("untracked") else 0))
                else:
                    con.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                (key, _j(value)))
        return self.settings_all()

    def process_match_set(self, app_id: str, spec: dict):
        with self.tx() as con:
            con.execute("""INSERT INTO process_match (app_id, names, cmdline_contains, untracked) VALUES (?, ?, ?, ?)
                           ON CONFLICT(app_id) DO UPDATE SET names = excluded.names,
                               cmdline_contains = excluded.cmdline_contains, untracked = excluded.untracked""",
                        (app_id, _j(spec.get("names", [])), _j(spec.get("cmdline_contains", [])), 1 if spec.get("untracked") else 0))

    # ---- icon overrides. Same shapes as before: an emoji string, or {"type": "file", "name": ...}
    def icon_overrides(self) -> dict:
        out = {}
        for app_id, kind, value in self.query("SELECT app_id, kind, value FROM icon_overrides"):
            out[app_id] = value if kind == "emoji" else {"type": "file", "name": value}
        return out

    def icon_set(self, app_id: str, override):
        kind, value = ("file", override["name"]) if isinstance(override, dict) else ("emoji", override)
        with self.tx() as con:
            con.execute("""INSERT INTO icon_overrides (app_id, kind, value) VALUES (?, ?, ?)
                           ON CONFLICT(app_id) DO UPDATE SET kind = excluded.kind, value = excluded.value""", (app_id, kind, value))
        return self.icon_overrides()

    def icon_remove(self, app_id: str):
        with self.tx() as con:
            con.execute("DELETE FROM icon_overrides WHERE app_id = ?", (app_id,))
        return self.icon_overrides()

    # ---- update state
    def updates_all(self) -> dict:
        return {a: _unj(d, {}) for a, d in self.query("SELECT app_id, data FROM update_state")}

    def update_set(self, app_id: str, entry: dict):
        with self.tx() as con:
            con.execute("""INSERT INTO update_state (app_id, data, checked_at) VALUES (?, ?, ?)
                           ON CONFLICT(app_id) DO UPDATE SET data = excluded.data, checked_at = excluded.checked_at""",
                        (app_id, _j(entry), entry.get("checked_at")))

    def updates_merge(self, results: dict):
        with self.tx() as con:
            con.executemany("""INSERT INTO update_state (app_id, data, checked_at) VALUES (?, ?, ?)
                               ON CONFLICT(app_id) DO UPDATE SET data = excluded.data, checked_at = excluded.checked_at""",
                            [(a, _j(e), e.get("checked_at")) for a, e in results.items()])

    def update_note_apply(self, app_id: str, info: dict):
        """Remember the result of an explicit update, keeping the last check alongside it."""
        current = self.updates_all().get(app_id, {})
        current["last_apply"] = info
        self.update_set(app_id, current)

    # ---- details cache + the user's saved links
    def details_get(self, cache_key: str):
        rows = self.query("SELECT data FROM details_cache WHERE cache_key = ?", (cache_key,))
        return _unj(rows[0][0]) if rows else None

    def details_set(self, cache_key: str, entry: dict):
        with self.tx() as con:
            con.execute("""INSERT INTO details_cache (cache_key, data, fetched_at) VALUES (?, ?, ?)
                           ON CONFLICT(cache_key) DO UPDATE SET data = excluded.data, fetched_at = excluded.fetched_at""",
                        (cache_key, _j(entry), entry.get("fetched_at") or time.time()))

    def details_drop(self, *cache_keys):
        with self.tx() as con:
            con.executemany("DELETE FROM details_cache WHERE cache_key = ?", [(k,) for k in cache_keys])

    def homepage_get(self, app_id: str):
        rows = self.query("SELECT homepage FROM details_overrides WHERE app_id = ?", (app_id,))
        return rows[0][0] if rows else None

    def homepage_set(self, app_id: str, homepage):
        with self.tx() as con:
            if homepage:
                con.execute("""INSERT INTO details_overrides (app_id, homepage) VALUES (?, ?)
                               ON CONFLICT(app_id) DO UPDATE SET homepage = excluded.homepage""", (app_id, homepage))
            else:
                con.execute("DELETE FROM details_overrides WHERE app_id = ?", (app_id,))

    # ---- what the launcher itself started
    def runtime_all(self) -> dict:
        return {a: {"kind": k, "pid": p, "started_at": s, "running": True}
                for a, k, p, s in self.query("SELECT app_id, kind, pid, started_at FROM runtime_state")}

    def runtime_set(self, app_id: str, kind: str, pid=None):
        with self.tx() as con:
            con.execute("""INSERT INTO runtime_state (app_id, kind, pid, started_at) VALUES (?, ?, ?, ?)
                           ON CONFLICT(app_id) DO UPDATE SET kind = excluded.kind, pid = excluded.pid, started_at = excluded.started_at""",
                        (app_id, kind, pid, time.time()))

    def runtime_pop(self, app_id: str):
        with self.tx() as con:
            con.execute("DELETE FROM runtime_state WHERE app_id = ?", (app_id,))

    # ---- log watch: sessions and entries
    def log_session_start(self, app_id, session, trigger, started, seconds, terms, text_logs):
        with self.tx() as con:
            con.execute("""INSERT OR REPLACE INTO log_sessions (app_id, session, trigger, started, seconds, terms, text_logs)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (app_id, session, trigger, started, seconds, _j(terms), _j(text_logs)))

    def log_entries_add(self, app_id, session, records):
        rows = []
        for r in records:
            extra = {k: v for k, v in r.items() if k not in ("type", "session", "ts", "level", "source", "reason", "message", "key")}
            rows.append((app_id, session, r["ts"], r["level"], r.get("source"), r.get("reason"), r["message"], r.get("key"), _j(extra)))
        with self.tx() as con:
            con.executemany("""INSERT INTO log_entries (app_id, session, ts, level, source, reason, message, key, extra)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)

    def log_session_end(self, app_id, session, end: dict):
        with self.tx() as con:
            con.execute("""UPDATE log_sessions SET ended = ?, entries = ?, errors = ?, warnings = ?, truncated = ?, cancelled = ?,
                               sources = ?, repeats = ? WHERE app_id = ? AND session = ?""",
                        (end["ended"], end["entries"], end["errors"], end["warnings"], 1 if end.get("truncated") else 0,
                         1 if end.get("cancelled") else 0, _j(end.get("sources", {})), _j(end.get("repeats", [])), app_id, session))
        self._prune_logs_daily()

    def _prune_logs_daily(self):
        try:
            now = time.time()
            last = float(self.meta_get("last_log_prune", 0) or 0)
            if not last:
                self.meta_set("last_log_prune", now)          # first time: start the clock, prune from tomorrow on
            elif now - last >= PRUNE_EVERY_SECONDS:
                self.meta_set("last_log_prune", now)
                self.prune_logs(now)
        except sqlite3.Error as exc:
            print(f"[db] could not prune old log history: {exc}", flush=True)

    def prune_logs(self, now=None, keep_days: int = LOG_KEEP_DAYS) -> int:
        """Delete watched-log sessions that started more than keep_days ago, with their entries. Returns sessions removed."""
        cutoff = (time.time() if now is None else now) - keep_days * 86400
        with self.tx() as con:
            con.execute("""DELETE FROM log_entries WHERE EXISTS (SELECT 1 FROM log_sessions s
                           WHERE s.app_id = log_entries.app_id AND s.session = log_entries.session AND s.started < ?)""", (cutoff,))
            removed = con.execute("DELETE FROM log_sessions WHERE started < ?", (cutoff,)).rowcount
            con.execute("DELETE FROM log_entries WHERE ts < ?", (cutoff,))      # strays whose session row is already gone
        return removed

    def log_history(self, app_id: str, limit: int = 200) -> list:
        """The newest `limit` records in the shape the history viewer expects: session_start, entry..., session_end.
        Three queries however long the history is, and only the entries of the sessions that are shown are read."""
        limit = max(1, min(int(limit), 2000))
        sessions = self.query("""SELECT session, trigger, started, ended, seconds, errors, warnings, entries, truncated, cancelled,
                                        terms, text_logs, sources, repeats FROM log_sessions WHERE app_id = ?
                                 ORDER BY started DESC, id DESC""", (app_id,))
        counts = dict(self.query("SELECT session, COUNT(*) FROM log_entries WHERE app_id = ? GROUP BY session", (app_id,)))
        shown, total = [], 0                      # newest sessions first, until `limit` records are covered
        for row in sessions:
            shown.append(row)
            total += 1 + counts.get(row[0], 0) + (1 if row[3] is not None else 0)
            if total >= limit:
                break
        names = [r[0] for r in shown]
        by_session = {n: [] for n in names}
        for i in range(0, len(names), 500):       # stay under SQLite's variable limit
            chunk = names[i:i + 500]
            for session, ts, level, source, reason, message, key, extra in self.query(
                    "SELECT session, ts, level, source, reason, message, key, extra FROM log_entries WHERE app_id = ? AND session IN (%s) "
                    "ORDER BY ts, id" % ",".join("?" * len(chunk)), (app_id, *chunk)):
                rec = {"type": "entry", "session": session, "ts": ts, "level": level, "source": source, "reason": reason,
                       "message": message, "key": key}
                rec.update(_unj(extra, {}) or {})
                by_session[session].append(rec)
        records = []
        for (session, trigger, started, ended, seconds, errors, warnings, entries, truncated, cancelled,
             terms, text_logs, sources, repeats) in reversed(shown):
            records.append({"type": "session_start", "session": session, "started": started, "trigger": trigger,
                            "seconds": seconds, "terms": _unj(terms, []), "text_logs": _unj(text_logs, [])})
            records.extend(by_session[session])
            if ended is not None:
                records.append({"type": "session_end", "session": session, "ended": ended, "entries": entries, "errors": errors,
                                "warnings": warnings, "truncated": bool(truncated), "sources": _unj(sources, {}),
                                "cancelled": bool(cancelled), "repeats": _unj(repeats, [])})
        return records[-limit:]

    def log_last_summaries(self) -> dict:
        """app id -> the most recent finished watch (for the card badges). Reads one row per app, not the whole table."""
        out = {}
        for app_id, session, started, ended, errors, warnings, seconds in self.query(
                """SELECT app_id, session, started, ended, errors, warnings, seconds FROM log_sessions s
                   WHERE ended IS NOT NULL
                     AND id = (SELECT id FROM log_sessions WHERE app_id = s.app_id AND ended IS NOT NULL
                               ORDER BY ended DESC, id DESC LIMIT 1)"""):
            out[app_id] = {"app_id": app_id, "session": session, "started": started, "ended": ended,
                           "errors": errors, "warnings": warnings, "seconds": seconds}
        return out

    # ---- the assistant's conversations
    def ai_chat_create(self, title: str) -> int:
        now = time.time()
        with self.tx() as con:
            cur = con.execute("INSERT INTO ai_chats (title, created, updated) VALUES (?, ?, ?)", (title[:80] or "New chat", now, now))
            return cur.lastrowid

    def ai_chats(self, limit: int = 50) -> list:
        return [{"id": i, "title": t, "created": c, "updated": u} for i, t, c, u in self.query(
            "SELECT id, title, created, updated FROM ai_chats ORDER BY updated DESC LIMIT ?", (limit,))]

    def ai_chat_exists(self, chat_id: int) -> bool:
        return bool(self.query("SELECT 1 FROM ai_chats WHERE id = ?", (chat_id,)))

    def ai_messages(self, chat_id: int, limit: int = 200) -> list:
        rows = self.query("SELECT id, role, content, ts, meta FROM ai_messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?", (chat_id, limit))
        return [{"id": i, "role": r, "content": c, "ts": ts, "meta": _unj(m, {})} for i, r, c, ts, m in reversed(rows)]

    def ai_message_add(self, chat_id: int, role: str, content: str, meta=None):
        now = time.time()
        with self.tx() as con:
            con.execute("INSERT INTO ai_messages (chat_id, role, content, ts, meta) VALUES (?, ?, ?, ?, ?)",
                        (chat_id, role, content, now, _j(meta or {})))
            con.execute("UPDATE ai_chats SET updated = ? WHERE id = ?", (now, chat_id))

    def ai_chat_delete(self, chat_id: int):
        with self.tx() as con:
            con.execute("DELETE FROM ai_messages WHERE chat_id = ?", (chat_id,))
            con.execute("DELETE FROM ai_chats WHERE id = ?", (chat_id,))

    # ---- counts (tests, README)
    def count(self, table: str) -> int:
        if table not in {"launch_events", "launch_summary", "log_sessions", "log_entries", "settings", "process_match",
                         "icon_overrides", "update_state", "details_cache", "details_overrides", "runtime_state",
                         "groups", "app_groups", "group_aliases", "ai_chats", "ai_messages"}:
            raise ValueError(table)
        return self.query(f"SELECT COUNT(*) FROM {table}")[0][0]


def get(data_dir) -> Store:
    """The Store for a data directory (created once per process)."""
    key = str(Path(data_dir).resolve())
    with _stores_lock:
        if key not in _stores:
            _stores[key] = Store(data_dir)
        return _stores[key]
