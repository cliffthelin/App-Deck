"""Per-app log watching.

When an app is powered on, watch the machine's logs for a configurable number of
seconds and keep the warnings/errors that relate to that app in a history file:

    <data dir>/applications/<app-id>/history.jsonl

Sources: the systemd journal (system + user, which includes kernel messages and
everything rsyslog mirrors) plus the plain-text logs that exist and are readable
(syslog, kern.log, auth.log, Xorg logs, ~/.xsession-errors, and any extra paths
from settings). The database (launcher.sqlite) is the record; history.jsonl is a readable copy. Nothing is written outside the data dir.
"""

import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import db

DEFAULT_SECONDS = 60
MAX_SECONDS = 3600
POLL_SECONDS = 3.0
MAX_ENTRIES_PER_SESSION = 500
MAX_MESSAGE_CHARS = 2000
MAX_TEXT_READ_BYTES = 1024 * 1024
MAX_JOURNAL_LINES = 20000
HISTORY_ROTATE_BYTES = 2 * 1024 * 1024

DEFAULT_LOG_FILES = (
    "/var/log/syslog",
    "/var/log/kern.log",
    "/var/log/auth.log",
    "/var/log/Xorg.0.log",
    "~/.xsession-errors",
    "~/.local/share/xorg/Xorg.0.log",
)

# Words too generic to identify an app inside a log message.
DENY_SUB = {
    "app", "apps", "application", "applications", "desktop", "launch", "launcher", "start", "run",
    "bin", "usr", "share", "local", "home", "opt", "the", "for", "and", "with", "gnome", "kde", "gtk",
    "linux", "ubuntu", "snap", "flatpak", "open", "manager", "editor", "viewer", "player", "tool",
    "tools", "system", "setup", "settings", "file", "files", "terminal", "client", "server", "service",
    "services", "code", "main", "test", "data", "program", "free", "project", "projects", "studio",
    "browser", "visual", "web", "media", "video", "audio", "music", "image", "images", "photo",
    "document", "documents", "office", "game", "games", "network", "update", "updates", "software",
    "display", "input", "monitor", "backup", "calendar", "mail", "email", "chat", "notes", "text",
    "paint", "draw", "design", "viewer", "reader", "writer", "builder", "creator", "center", "centre",
}
# Interpreters/shells/wrappers: matching on these would claim every script's logs.
DENY_EXACT = {
    "sh", "bash", "dash", "zsh", "env", "sudo", "python", "python3", "node", "java", "perl", "ruby",
    "snap", "flatpak", "systemctl", "systemd", "dbus-daemon", "gnome-shell", "gnome-session", "xorg",
    "xwayland", "nohup", "setsid", "exec", "run", "start", "launch", "main",
}

ERROR_RE = re.compile(
    r"\b(error|errors|fatal|critical|crash(?:ed|es)?|segfault|segmentation fault|traceback|exception|"
    r"panic|failed|failure|denied|aborted|killed|out of memory)\b", re.IGNORECASE)
WARN_RE = re.compile(
    r"\b(warn|warning|warnings|deprecated|timeout|timed out|unable to|cannot|can't|not found|missing|retry|retrying)\b",
    re.IGNORECASE)

_lock = threading.RLock()
_watches = {}          # app_id -> Watch (only while running)
_prev_running = None   # set of app ids seen running at the last observe_running()


def safe_id(app_id: str) -> str:
    """Filesystem-safe folder name for an app id (ids come from our own scan, but never trust them)."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", app_id or "")[:120].lstrip(".")
    return cleaned or "unknown"


def app_dir(base_dir: Path, app_id: str) -> Path:
    return Path(base_dir) / "applications" / safe_id(app_id)


def clamp_seconds(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_SECONDS
    return max(0, min(MAX_SECONDS, n))


# --------------------------------------------------------------------------- relevance

def _norm_words(text: str):
    return [w for w in re.split(r"[^a-z0-9]+", (text or "").lower()) if w]


def _exec_names(exec_str: str):
    """Program names from an Exec line: first couple of real tokens, skipping wrappers and options."""
    try:
        toks = shlex.split(exec_str or "")
    except ValueError:
        toks = (exec_str or "").split()
    names, i = [], 0
    while i < len(toks) and len(names) < 2:
        tok = toks[i]
        i += 1
        if tok.startswith("-") or "=" in tok:
            continue
        base = os.path.basename(tok)
        if base in DENY_EXACT:
            if base in ("sh", "bash", "dash", "zsh") and i < len(toks) and toks[i] == "-c":
                break     # inline script: there is no program name to learn from it
            continue
        names.append(base)
    return names


def build_terms(app: dict, spec_names=()):
    """(exact, sub) term sets that identify this app in logs.

    exact: whole identifiers (log identifier / process name / exe / unit equals it)
    sub:   words (>=4 chars) that may appear inside a log message or unit name
    """
    raw = {app.get("id", ""), app.get("name", "")}
    raw.update(spec_names or ())
    raw.update(_exec_names(app.get("exec", "")))
    exact, sub = set(), set()
    for r in raw:
        r = (r or "").lower().strip()
        if not r:
            continue
        r = re.sub(r"\.(desktop|service|appimage)$", "", r)
        for cand in {r, r.rsplit(".", 1)[-1]}:      # org.example.App -> app
            if len(cand) >= 3 and cand not in DENY_EXACT:
                exact.add(cand)
        for w in _norm_words(r):
            if len(w) >= 4 and w not in DENY_SUB and w not in DENY_EXACT:
                sub.add(w)
    return exact, sub


def _compile(terms):
    terms = sorted((t for t in terms if t), key=len, reverse=True)
    if not terms:
        return None
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(t) for t in terms) + r")(?![a-z0-9])", re.IGNORECASE)


class Matcher:
    def __init__(self, app, spec_names, pids_fn):
        self.exact, self.sub = build_terms(app, spec_names)
        self.field_re = _compile(self.exact | self.sub)
        self.msg_re = _compile({t for t in (self.exact | self.sub) if len(t) >= 4})
        self.pids_fn = pids_fn
        self.pids = set()

    @property
    def terms(self):
        return sorted(self.exact | self.sub)

    def refresh_pids(self):
        try:
            self.pids |= {int(p) for p in (self.pids_fn() or ())}
        except Exception:
            pass

    def match_journal(self, e: dict, message: str):
        try:
            pid = int(e.get("_PID") or 0)
        except ValueError:
            pid = 0
        if pid and pid in self.pids:
            return "pid"
        for field in ("SYSLOG_IDENTIFIER", "_COMM"):
            v = str(e.get(field) or "").lower()
            if v and v in self.exact:
                return "ident"
        exe = os.path.basename(str(e.get("_EXE") or "")).lower()
        if exe and exe in self.exact:
            return "exe"
        if self.field_re:
            for field in ("_SYSTEMD_UNIT", "_SYSTEMD_USER_UNIT", "USER_UNIT", "UNIT", "_SYSTEMD_CGROUP"):
                v = str(e.get(field) or "")
                if v and self.field_re.search(v):
                    return "unit"
        if self.msg_re and self.msg_re.search(message):
            return "message"
        return None

    def match_text(self, line: str):
        m = re.search(r"\[(\d+)\]", line)
        if m and int(m.group(1)) in self.pids:
            return "pid"
        if self.msg_re and self.msg_re.search(line):
            return "message"
        return None


def classify(priority, message: str, strong: bool):
    """'error' | 'warning' | None. Journal priority wins; otherwise the text decides."""
    try:
        p = int(priority)
    except (TypeError, ValueError):
        p = None
    if p is not None and p <= 3:
        return "error"
    if p == 4:
        return "warning"
    if p is None or strong:     # unlabeled text lines, or info-level lines from the app itself
        if ERROR_RE.search(message):
            return "error"
        if WARN_RE.search(message):
            return "warning"
    return None


# --------------------------------------------------------------------------- collectors

def _journal_message(e: dict) -> str:
    m = e.get("MESSAGE", "")
    if isinstance(m, list):      # binary message is delivered as a byte array
        try:
            m = bytes(m).decode("utf-8", "replace")
        except (TypeError, ValueError):
            m = ""
    return str(m)


def collect_journal(cursor, since_epoch):
    """New journal entries (dicts) and the new cursor. Never raises."""
    cmd = ["journalctl", "--no-pager", "-q", "-o", "json"]
    cmd += [f"--after-cursor={cursor}"] if cursor else [f"--since=@{int(since_epoch)}"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.TimeoutExpired):
        return [], cursor
    entries = []
    for line in (proc.stdout or "").splitlines()[:MAX_JOURNAL_LINES]:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            entries.append(e)
            cursor = e.get("__CURSOR", cursor)
    return entries, cursor


class TextTail:
    """Follows a text log from the offset it had when the watch began."""

    def __init__(self, path: Path):
        self.path = path
        self.pos = None
        self.rest = ""
        try:
            self.pos = path.stat().st_size
            with open(path, "rb"):
                pass
        except OSError:
            self.pos = None     # missing or unreadable: skipped

    @property
    def usable(self):
        return self.pos is not None

    def poll(self):
        if self.pos is None:
            return []
        try:
            size = self.path.stat().st_size
            if size < self.pos:                 # rotated/truncated
                self.pos, self.rest = 0, ""
            if size == self.pos:
                return []
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = f.read(min(size - self.pos, MAX_TEXT_READ_BYTES))
            self.pos += len(data)
        except OSError:
            return []
        text = self.rest + data.decode("utf-8", "replace")
        lines = text.split("\n")
        self.rest = lines.pop()                 # last piece may be incomplete
        return [ln for ln in lines if ln.strip()]


_SYSLOG_PREFIX = re.compile(r"^\S+\s+\S+\s+(?:[^\s:\[]+(?:\[\d+\])?):\s+")


def _dedupe_key(message: str, from_text: bool = False) -> str:
    """Same message from the journal and from rsyslog's copy of it must collapse to one entry."""
    text = re.sub(r"\s+", " ", message.strip().lower())
    if from_text:
        text = _SYSLOG_PREFIX.sub("", text)
    return hashlib.sha1(text[-160:].encode("utf-8", "replace")).hexdigest()


# --------------------------------------------------------------------------- history storage

def _append(base_dir: Path, app_id: str, records):
    d = app_dir(base_dir, app_id)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = d / "history.jsonl"
    with _lock:
        try:
            if path.exists() and path.stat().st_size > HISTORY_ROTATE_BYTES:
                os.replace(path, d / "history.1.jsonl")
        except OSError:
            pass
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _db(base_dir):
    return db.get(base_dir)


def read_history(base_dir: Path, app_id: str, limit: int = 200):
    """Most recent records of one app (oldest first), from the database."""
    try:
        return _db(base_dir).log_history(app_id, limit)
    except sqlite3.Error as exc:
        print(f"[logwatch] could not read history for {app_id}: {exc}", flush=True)
        return []


def summaries(base_dir: Path) -> dict:
    """app id -> last finished watch, for the card badges."""
    try:
        return _db(base_dir).log_last_summaries()
    except sqlite3.Error as exc:
        print(f"[logwatch] could not read summaries: {exc}", flush=True)
        return {}


# --------------------------------------------------------------------------- the watch

class Watch(threading.Thread):
    def __init__(self, app, spec_names, pids_fn, seconds, base_dir, trigger, log_files):
        super().__init__(daemon=True, name=f"logwatch-{app['id']}")
        self.app = app
        self.seconds = seconds
        self.base_dir = Path(base_dir)
        self.trigger = trigger
        self.matcher = Matcher(app, spec_names, pids_fn)
        self.session = time.strftime("%Y%m%dT%H%M%S", time.localtime()) + f"-{os.getpid()}"
        self.started = time.time()
        self.cursor = None
        self.since = self.started - 1.0
        self.tails = [t for t in (TextTail(Path(os.path.expanduser(p))) for p in log_files) if t.usable]
        self.seen = {}           # dedupe key -> repeat count
        self.entries = 0
        self.counts = {"error": 0, "warning": 0}
        self.sources = {}
        self.truncated = False
        self.cancelled = threading.Event()

    def _db(self, fn):
        """A database hiccup must never stop a watch: log it and carry on (the .jsonl copy is still written)."""
        try:
            fn(_db(self.base_dir))
        except sqlite3.Error as exc:
            print(f"[logwatch] {self.app['id']}: database write failed: {exc}", flush=True)

    # -- state for the UI
    def status(self):
        left = max(0, self.started + self.seconds - time.time())
        return {"id": self.app["id"], "started": self.started, "seconds": self.seconds,
                "seconds_left": round(left), "entries": self.entries, "trigger": self.trigger}

    def _record(self, source, level, message, reason, extra, from_text=False):
        key = _dedupe_key(message, from_text)
        if key in self.seen:
            self.seen[key] += 1
            return None
        if self.entries >= MAX_ENTRIES_PER_SESSION:
            self.truncated = True
            return None
        self.seen[key] = 1
        self.entries += 1
        self.counts[level] += 1
        self.sources[source] = self.sources.get(source, 0) + 1
        rec = {"type": "entry", "session": self.session, "ts": extra.pop("ts", time.time()),
               "level": level, "source": source, "reason": reason,
               "message": message[:MAX_MESSAGE_CHARS], "key": key[:12]}
        rec.update({k: v for k, v in extra.items() if v not in (None, "")})
        return rec

    def _poll_once(self):
        self.matcher.refresh_pids()
        out = []
        entries, self.cursor = collect_journal(self.cursor, self.since)
        for e in entries:
            msg = _journal_message(e)
            reason = self.matcher.match_journal(e, msg)
            if not reason:
                continue
            level = classify(e.get("PRIORITY"), msg, strong=reason != "message")
            if not level:
                continue
            try:
                ts = int(e.get("__REALTIME_TIMESTAMP", "0")) / 1e6 or time.time()
            except ValueError:
                ts = time.time()
            rec = self._record("journal", level, msg, reason, {
                "ts": ts, "ident": e.get("SYSLOG_IDENTIFIER") or e.get("_COMM"),
                "unit": e.get("_SYSTEMD_UNIT") or e.get("_SYSTEMD_USER_UNIT"),
                "pid": e.get("_PID"), "priority": e.get("PRIORITY"), "transport": e.get("_TRANSPORT")})
            if rec:
                out.append(rec)
        for tail in self.tails:
            for line in tail.poll():
                reason = self.matcher.match_text(line)
                if not reason:
                    continue
                level = classify(None, line, strong=True)
                if not level:
                    continue
                rec = self._record(tail.path.name, level, line, reason, {"file": str(tail.path)}, from_text=True)
                if rec:
                    out.append(rec)
        if out:
            _append(self.base_dir, self.app["id"], out)
            self._db(lambda s: s.log_entries_add(self.app["id"], self.session, out))

    def run(self):
        try:
            start = {"type": "session_start", "session": self.session, "started": self.started,
                     "trigger": self.trigger, "seconds": self.seconds, "terms": self.matcher.terms,
                     "text_logs": [str(t.path) for t in self.tails]}
            _append(self.base_dir, self.app["id"], [start])
            self._db(lambda s: s.log_session_start(self.app["id"], self.session, self.trigger, self.started, self.seconds,
                                                   start["terms"], start["text_logs"]))
            deadline = self.started + self.seconds
            while not self.cancelled.is_set() and time.time() < deadline:
                self._poll_once()
                self.cancelled.wait(min(POLL_SECONDS, max(0.1, deadline - time.time())))
            if not self.cancelled.is_set():
                self._poll_once()     # last sweep, so nothing between the final poll and the deadline is lost
            self._finish()
        except Exception as exc:       # never let a watch thread die silently
            print(f"[logwatch] {self.app['id']}: {exc!r}", flush=True)
        finally:
            with _lock:
                if _watches.get(self.app["id"]) is self:
                    del _watches[self.app["id"]]

    def _finish(self):
        repeats = sorted(((k, n) for k, n in self.seen.items() if n > 1), key=lambda kv: -kv[1])[:20]
        end = {"type": "session_end", "session": self.session, "ended": time.time(),
               "entries": self.entries, "errors": self.counts["error"], "warnings": self.counts["warning"],
               "truncated": self.truncated, "sources": self.sources,
               "cancelled": self.cancelled.is_set(),
               "repeats": [{"key": k[:12], "count": n} for k, n in repeats]}
        _append(self.base_dir, self.app["id"], [end])
        self._db(lambda s: s.log_session_end(self.app["id"], self.session, end))


# --------------------------------------------------------------------------- public API

def begin_watch(app, spec_names, pids_fn, seconds, base_dir, trigger="launch", log_files=DEFAULT_LOG_FILES):
    """Start watching for this app. Returns the Watch, or None (disabled / already watching)."""
    seconds = clamp_seconds(seconds)
    if seconds <= 0:
        return None
    with _lock:
        if app["id"] in _watches:
            return None
        w = Watch(app, spec_names, pids_fn, seconds, base_dir, trigger, list(log_files))
        _watches[app["id"]] = w
    w.start()
    return w


def cancel_watch(app_id: str):
    with _lock:
        w = _watches.get(app_id)
    if w:
        w.cancelled.set()


def active_watches():
    with _lock:
        return [w.status() for w in _watches.values()]


def observe_running(running_ids):
    """Ids that just turned from off to on since the last call (first call returns none:
    apps already running when the server started were not powered on by anyone we saw)."""
    global _prev_running
    now = set(running_ids)
    with _lock:
        prev, _prev_running = _prev_running, now
    return set() if prev is None else now - prev
