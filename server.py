#!/usr/bin/env python3
"""Local app launcher backend.

Serves the local HTML launcher UI (index.html) and executes launch commands
for apps discovered from desktop entry files and systemd services.

Run:  python3 server.py
Then open:  http://127.0.0.1:8000/
"""

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # sibling modules, even under `python -I`
import db  # noqa: E402  the launcher's single SQLite database
import ai  # noqa: E402  the assistant (local model or subscription)
import details  # noqa: E402  app details from local package metadata
import discover  # noqa: E402  direct search of installed apps and download sources
import drives  # noqa: E402  which drive an app lives on, missing launchers
import groups  # noqa: E402  arranging apps into groups
import icons  # noqa: E402  real app icons + user overrides
import backup  # noqa: E402  export / import of your settings and customizations
import associate  # noqa: E402  filing apps no rule could place (rules first, the assistant for the rest)
import detect  # noqa: E402  what this computer has (read-only checks)
import helpdocs  # noqa: E402  the training documents shown on the Help page
import logwatch  # noqa: E402  per-app log watch + history
import migrate  # noqa: E402  one-time import of the old JSON files
import procs  # noqa: E402  recognising and stopping an app's processes
import updates  # noqa: E402  read-only update checks (snap/flatpak/deb)
import usage  # noqa: E402  launch log (SQLite) + the frequently-opened list
import webdetails  # noqa: E402  public web pages for the details modal (on request)
import scan  # noqa: E402  reading desktop entries and services
import search  # noqa: E402  searching what is installed
import settings_store  # noqa: E402  settings validation/defaults

HOST = "127.0.0.1"
PORT = int(os.environ.get("LAUNCHER_PORT", "8000"))
# Only requests addressed to the loopback name+port are served (blocks DNS rebinding).
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ALLOWED_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}
MAX_BODY_BYTES = 64 * 1024
MAX_IMPORT_BYTES = 16 * 1024 * 1024        # a settings file with uploaded icons in it

_DEFAULT_APP_DIRS = scan.default_app_dirs()          # the freedesktop rule + the Snap/Flatpak export folders
# LAUNCHER_APP_DIRS / LAUNCHER_DATA_DIR let a test run against a throwaway directory.
_env_dirs = os.environ.get("LAUNCHER_APP_DIRS")
APP_DIRS = [Path(p) for p in _env_dirs.split(":") if p] if _env_dirs else _DEFAULT_APP_DIRS

_BASE_DIR = Path(__file__).resolve().parent
# Everything the launcher remembers lives in <data dir>/launcher.sqlite (see db.py). By default the data dir is ./data.
# Files from the old layout (JSON files beside the code) are migrated into the database once, then moved to data/legacy/.
DATA_DIR = Path(os.environ.get("LAUNCHER_DATA_DIR") or _BASE_DIR / "data")
LEGACY_DIR = DATA_DIR if os.environ.get("LAUNCHER_DATA_DIR") else _BASE_DIR

# Process groups this server instance started itself; only these may be signalled.
OWNED_PGIDS = set()

EMOJI_CHOICES = scan.EMOJI_CHOICES


def scan_apps():
    return scan.scan_apps(APP_DIRS)


def scan_services():
    return scan.scan_services()


def store() -> db.Store:
    """The launcher's database (launcher.sqlite in the data dir)."""
    return db.get(DATA_DIR)


def init_store() -> dict:
    """Open the database and, once, migrate the old JSON files into it. Called at startup."""
    report = migrate.run(store(), DATA_DIR, LEGACY_DIR)
    if report["status"] == "done":
        print(f"[launcher] migrated old files into launcher.sqlite: {report['counts']}", flush=True)
    for note in report["notes"]:
        print(f"[launcher] migration note: {note}", flush=True)
    return report


def get_icon_overrides():
    return store().icon_overrides()


def set_icon_override(app_id: str, icon: str):
    """Set an emoji override; an empty icon removes the override (and any uploaded image)."""
    icons.remove_upload(DATA_DIR, app_id)
    return store().icon_set(app_id, icon) if icon else store().icon_remove(app_id)


def apps_payload() -> dict:
    """What /api/apps and /api/rescan return: apps (with usable icons), services and drive summary."""
    apps = cached("apps", 30, scan_apps)
    grouped = groups.apply(apps, groups.read_state(store()))          # category = the group you arranged
    return {"apps": icons.decorate(grouped, get_icon_overrides(), DATA_DIR),
            "services": cached("services", 60, scan_services), "drives": drives.summarize(apps)}


def get_update_state():
    return store().updates_all()


def load_settings() -> dict:
    return store().settings_all()


def get_process_match(app_id: str):
    return (load_settings().get("process_match") or {}).get(app_id)


def set_process_match(app_id: str, spec: dict) -> None:
    store().process_match_set(app_id, spec)


def set_update_state(app_id: str, info: dict):
    return store().update_set(app_id, info)


_scan_cache = {}


def cached(key: str, ttl: float, fn):
    """Short-lived cache so status polling does not rescan the system each call."""
    now = time.monotonic()
    hit = _scan_cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = fn()
    _scan_cache[key] = (now, value)
    return value


def find_target(kind: str, app_id: str):
    """Look up an app or service by id in the server's own scan (never trust the client's command)."""
    items = cached("services", 60, scan_services) if kind == "service" else cached("apps", 30, scan_apps)
    return next((i for i in items if i["id"] == app_id), None)


def group_alive(pgid) -> bool:
    """True while any process is left in the process group.

    The launcher starts apps through `sh -c`, which may exit while the app (or
    its re-exec'd child) keeps running in the same group, so the group is what
    tells us whether the app is still up.
    """
    try:
        pgid = int(pgid)
    except (TypeError, ValueError):
        return False
    if pgid <= 1:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except OSError:  # no such group, or a group owned by another user
        return False


def services_active(units) -> dict:
    """One `systemctl is-active` call for all units (needs no sudo)."""
    if not units:
        return {}
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", *units],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {u: False for u in units}
    lines = (proc.stdout or "").splitlines()
    return {u: i < len(lines) and lines[i].strip() == "active" for i, u in enumerate(units)}


def start_app_state(app_id: str, kind: str, pid=None):
    store().runtime_set(app_id, kind, pid)


def stop_app_state(app_id: str, kind: str):
    store().runtime_pop(app_id)


def start_app(app_id: str, exec_str: str, workdir: str = "") -> dict:
    """Start an app detached (own session/process group) so the backend does not block on it."""
    try:
        proc = subprocess.Popen(
            ["sh", "-c", exec_str],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True,
            cwd=workdir if workdir and os.path.isdir(workdir) else None,      # the .desktop file's Path=
        )
    except OSError as exc:
        return {"ok": False, "output": "", "error": str(exc)}
    OWNED_PGIDS.add(proc.pid)
    try:
        rc = proc.wait(timeout=0.4)
    except subprocess.TimeoutExpired:
        rc = None
        threading.Thread(target=proc.wait, daemon=True).start()  # reap, no zombie
    if rc not in (None, 0):
        OWNED_PGIDS.discard(proc.pid)
        return {"ok": False, "output": "", "error": f"command exited immediately with code {rc}"}
    start_app_state(app_id, "app", pid=proc.pid)
    return {"ok": True, "output": f"started pid {proc.pid}", "error": "", "pid": proc.pid}


STOP_WAIT_SECONDS = 3.0


def stop_app(app_id: str, force: bool = False) -> dict:
    """Stop an app. First the process group this server started (clean and exact); otherwise whatever
    processes match the app's name (see procs.py for the safety rules). Never pkill/killall."""
    entry = store().runtime_all().get(app_id)
    if entry and entry.get("kind") != "service":
        pgid = entry.get("pid")
        if not group_alive(pgid):
            stop_app_state(app_id, "app")
            OWNED_PGIDS.discard(pgid)
        elif pgid in OWNED_PGIDS:
            try:
                os.killpg(int(pgid), signal.SIGKILL if force else signal.SIGTERM)
            except OSError as exc:
                return {"ok": False, "output": "", "error": str(exc), "stopped": False}
            deadline = time.monotonic() + STOP_WAIT_SECONDS
            while time.monotonic() < deadline and group_alive(pgid):
                time.sleep(0.1)
            stopped = not group_alive(pgid)
            if stopped:
                stop_app_state(app_id, "app")
                OWNED_PGIDS.discard(pgid)
            return {"ok": True, "stopped": stopped, "output": f"signal sent to process group {pgid}",
                    "error": "" if stopped else f"still running after {STOP_WAIT_SECONDS:.0f}s"}
    target = find_target("app", app_id)
    res = procs.stop_matching(procs.process_match_for(target, load_settings()), force=force) if target else \
        {"ok": False, "stopped": False, "signalled": [], "remaining": [], "error": "unknown app"}
    if res["ok"] and res["stopped"]:
        stop_app_state(app_id, "app")
    return {"ok": res["ok"], "stopped": res["stopped"], "error": res["error"],
            "output": f"signalled {len(res['signalled'])} process(es)" if res["signalled"] else "nothing was running"}


def run_command(argv, elevated: bool, timeout: int = 30):
    """Run argv directly (no shell). Elevated commands use `sudo -n` and never prompt."""
    full = ["sudo", "-n", *argv] if elevated else list(argv)
    try:
        proc = subprocess.run(full, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "", "error": "timed out"}
    except OSError as exc:
        return {"ok": False, "output": "", "error": str(exc)}
    output = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    combined = "\n".join(x for x in (output, err) if x)
    if proc.returncode == 0:
        return {"ok": True, "output": combined, "error": ""}
    needs_sudo = elevated and ("password is required" in err or "interactive authentication" in err)
    error = (f"needs sudo (no passwordless sudo here). Run in a terminal: {shlex.join(['sudo', *argv])}"
             if needs_sudo else f"exit {proc.returncode}")
    return {"ok": False, "output": combined, "error": error, "needs_sudo": needs_sudo}


def check_app_update(app) -> dict:
    """Read-only check of one app (package-manager listings are reused for 5 minutes)."""
    entry = updates.check([app])[app["id"]]
    set_update_state(app["id"], entry)
    return entry


def check_updates() -> dict:
    """Read-only scan of every app that still exists. Never runs an update."""
    apps = [a for a in cached("apps", 30, scan_apps) if a.get("exists", True)]
    results = updates.check(apps, force=True)
    store().updates_merge(results)
    store().meta_set("last_full_check", time.time())
    return {"results": results}


def apply_update(app) -> dict:
    """Run the update command. Only reachable from POST /api/update with confirm=true."""
    origin = updates.origins([app])[app["id"]]
    argv, text, needs_root = updates.update_command(origin)
    if not argv:
        return {"ok": False, "output": "", "error": "no update command known for this app", "cmd": None}
    res = run_command(argv, elevated=needs_root, timeout=900)
    info = {**res, "cmd": text, "at": time.time()}
    store().update_note_apply(app["id"], info)
    updates.clear_cache()
    return info


def update_scheduler():
    """Background: run the read-only full check when the 'update_scan' setting says it is due."""
    time.sleep(60)
    while True:
        try:
            every = {"daily": 86400, "weekly": 7 * 86400}.get(settings_store.with_defaults(load_settings())["update_scan"])
            last = store().meta_get("last_full_check", 0)
            if every and time.time() - last >= every:
                check_updates()
        except Exception as exc:  # the scheduler must never die silently
            print(f"[launcher] scheduled update check failed: {exc!r}", flush=True)
        time.sleep(600)


def get_status():
    """Running state: apps via /proc name matching, services via systemctl is-active."""
    service_ids = []
    state = store().runtime_all()
    for aid in sorted(state):
        entry = state[aid]
        if entry.get("kind") == "service":
            service_ids.append(aid)
    active = services_active(service_ids)
    services = [{"id": u, "kind": "service", "running": bool(active.get(u))} for u in service_ids]

    procs_now = procs.proc_scan()
    settings = load_settings()
    running = {}
    for app in cached("apps", 30, scan_apps):
        pids = procs.match_pids(procs.process_match_for(app, settings), procs_now)
        if pids:
            running[app["id"]] = {"running": True, "pid": pids[0]["pid"], "kind": "app"}
    apps = [{"id": aid, "kind": "app", "running": True, "pid": v.get("pid")} for aid, v in sorted(running.items())]
    # An app that turned on without the launcher (started from the menu, a terminal...) gets a watch too.
    by_id = {a["id"]: a for a in cached("apps", 30, scan_apps)}
    for aid in logwatch.observe_running(running):
        if aid in by_id:
            usage.record(DATA_DIR, aid, "app", "detected")     # a launch seconds ago is not counted twice
            start_log_watch(by_id[aid], "detected")
    return {"apps": apps, "services": services}


def get_details(app: dict, kind: str, refresh: bool = False) -> dict:
    """Details for an app/service: from the 7-day cache, or read fresh from the local package metadata."""
    key = f"{kind}:{app['id']}"
    entry = store().details_get(key)
    if refresh or not details.fresh(entry):
        entry = details.build_details(app, kind, store().homepage_get(app["id"]))
        store().details_set(key, entry)
    return entry


def cached_web_details(app: dict, kind: str):
    """The saved online lookup for an app (no network), or None if there is none / it is stale."""
    entry = store().details_get(f"web:{kind}:{app['id']}")
    return entry if details.fresh(entry) else None


def lookup_web_details(app: dict, kind: str) -> dict:
    """Read the app's public web pages (explicitly requested by the user) and save the result."""
    info = get_details(app, kind)
    entry = webdetails.lookup(info["origin"], info, store().homepage_get(app["id"]))
    store().details_set(f"web:{kind}:{app['id']}", entry)
    return entry


def ai_context():
    """What the assistant may look at: your apps (with your groups), your services, and what is running."""
    original = [a for a in cached("apps", 30, scan_apps) if a.get("exists", True)]
    state = groups.read_state(store())
    names = {a["id"]: a["name"] for a in original}
    running = [names[x["id"]] for x in get_status()["apps"] if x["running"] and x["id"] in names]
    return (groups.apply(original, state), cached("services", 60, scan_services),
            groups.listing(cached("apps", 30, scan_apps), state), running)


def grouped_apps():
    """(your apps with your groups applied, the names of your groups) for the filing suggestions."""
    original = [a for a in cached("apps", 30, scan_apps) if a.get("exists", True)]
    state = groups.read_state(store())
    return groups.apply(original, state), [g["name"] for g in groups.listing(original, state)]


def ai_settings() -> dict:
    return settings_store.with_defaults(load_settings())


def start_log_watch(app: dict, trigger: str):
    """Begin the per-app log watch (duration comes from the log_watch_seconds setting; 0 disables)."""
    settings = settings_store.with_defaults(load_settings())
    spec = procs.process_match_for(app, settings) if app.get("kind") != "service" else {"names": []}

    def pids():
        return {p["pid"] for p in procs.match_pids(spec, procs.proc_scan())} if spec.get("names") or spec.get("cmdline_contains") else set()

    files = list(logwatch.DEFAULT_LOG_FILES) + list(settings.get("log_files") or [])
    return logwatch.begin_watch(app, spec.get("names") or [], pids, settings["log_watch_seconds"],
                                DATA_DIR, trigger=trigger, log_files=files)


class BadRequest(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[launcher] {self.address_string()} - {fmt % args}", flush=True)

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _internal_error(self, where: str):
        """Something unexpected: log it and answer with JSON instead of silently dropping the connection."""
        print(f"[launcher] unexpected error in {where} {self.path}:\n{traceback.format_exc()}", flush=True)
        try:
            self._send_json({"ok": False, "error": "internal error (see the launcher's console)"}, 500)
        except OSError:
            pass

    def _guard(self, is_post: bool) -> bool:
        """Reject requests that did not come from this machine's own launcher page."""
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            self._send_json({"ok": False, "error": "bad host"}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ALLOWED_ORIGINS:
            self._send_json({"ok": False, "error": "bad origin"}, 403)
            return False
        if is_post:
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._send_json({"ok": False, "error": "Content-Type must be application/json"}, 415)
                return False
        return True

    def _send_static(self, name: str):
        """Serve a .js/.css file from ./static (flat names only: no path traversal)."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.(js|css)", name):
            raise BadRequest("not found", 404)
        try:
            body = (Path(__file__).resolve().parent / "static" / name).read_bytes()
        except OSError:
            raise BadRequest("not found", 404)
        ctype = "text/javascript" if name.endswith(".js") else "text/css"
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_icon(self, app_id: str):
        """Serve an app's icon (override first, then its own). Type is checked from the file's bytes."""
        target = find_target("app", app_id)
        path = icons.icon_for(target, get_icon_overrides(), DATA_DIR) if target else None
        if not path:
            raise BadRequest("no icon", 404)
        try:
            body, ctype = icons.read_icon(path)
        except (OSError, ValueError):
            raise BadRequest("no icon", 404)
        etag = f'"{path.stat().st_mtime_ns:x}-{len(body):x}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")   # revalidate: a changed icon shows up at once
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self, limit: int = MAX_BODY_BYTES) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise BadRequest("bad Content-Length")
        if length > limit:
            raise BadRequest("body too large", 413)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") if length else "{}")
        except (ValueError, UnicodeDecodeError):
            raise BadRequest("bad json")
        if not isinstance(payload, dict):
            raise BadRequest("json body must be an object")
        return payload

    def _target(self, kind: str, app_id):
        if kind not in ("app", "service") or not isinstance(app_id, str):
            raise BadRequest("bad kind or id")
        target = find_target(kind, app_id)
        if not target:
            raise BadRequest(f"unknown target: {app_id}", 404)
        return target

    def do_GET(self):
        if not self._guard(False):
            return
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path == "/":
                try:
                    body = (Path(__file__).resolve().parent / "index.html").read_bytes()
                except OSError:
                    self._send_json({"error": "index.html missing"}, 404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Frame-Options", "DENY")                      # no clickjacking from another page
                self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
            elif path.startswith("/static/"):
                self._send_static(path[len("/static/"):])
            elif path == "/api/apps":
                self._send_json(apps_payload())
            elif path == "/api/status":
                self._send_json(get_status())
            elif path == "/api/icons":
                ov = get_icon_overrides()
                self._send_json({"overrides": icons.emoji_overrides(ov), "files": icons.file_override_ids(ov)})
            elif path.startswith("/api/icon/"):
                self._send_icon(urllib.parse.unquote(path[len("/api/icon/"):]))
            elif path == "/api/settings":
                self._send_json({"settings": settings_store.with_defaults(load_settings()),
                                 "log_files_builtin": list(logwatch.DEFAULT_LOG_FILES)})
            elif path == "/api/history":
                app_id = qs.get("id", [""])[0]
                if not app_id:
                    raise BadRequest("id required")
                try:
                    limit = int(qs.get("limit", ["200"])[0])
                except ValueError:
                    raise BadRequest("bad limit")
                self._send_json({"id": app_id, "records": logwatch.read_history(DATA_DIR, app_id, limit),
                                 "watching": next((w for w in logwatch.active_watches() if w["id"] == app_id), None)})
            elif path == "/api/updates":
                stored = get_update_state()
                self._send_json({"updates": {k: v for k, v in stored.items() if "update_available" in v},
                                 "meta": {"last_full_check": store().meta_get("last_full_check", 0)}})
            elif path == "/api/export":
                body = json.dumps(backup.export_doc(store(), DATA_DIR), indent=2, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="appdeck-settings-{time.strftime("%Y%m%d-%H%M")}.json"')
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/groups":
                apps = cached("apps", 30, scan_apps)
                self._send_json({"groups": groups.listing(apps, groups.read_state(store()))})
            elif path == "/api/docs":
                self._send_json({"docs": helpdocs.listing()})
            elif path.startswith("/api/docs/"):
                doc = helpdocs.read(path[len("/api/docs/"):])
                self._send_json(doc if doc else {"error": "not found"}, 200 if doc else 404)
            elif path == "/api/detect":
                apps_now, names = grouped_apps()
                self._send_json(detect.run(APP_DIRS, DATA_DIR, PORT, associate.overview(apps_now, names)))
            elif path == "/api/associate":
                apps_now, names = grouped_apps()
                self._send_json(associate.overview(apps_now, names))
            elif path == "/api/ai/config":
                s = ai_settings()
                self._send_json({"settings": {k: s[k] for k in s if k.startswith("ai_")}, "status": ai.status(s)})
            elif path == "/api/ai/models":
                configured = ai_settings().get("ai_base_url", "")
                asked = qs.get("base_url", [""])[0]
                try:
                    base = settings_store._ai_base_url(asked) if asked else configured
                except ValueError as exc:
                    raise BadRequest(str(exc))
                if not base:
                    raise BadRequest("no server address")
                # The API key goes only to the server saved in Settings, never to an address typed into the URL.
                self._send_json({"models": ai.list_models(base, ai_settings(), send_key=(base == configured))})
            elif path == "/api/ai/chats":
                self._send_json({"chats": store().ai_chats()})
            elif path == "/api/ai/chat":
                try:
                    chat_id = int(qs.get("id", [""])[0])
                except ValueError:
                    raise BadRequest("bad id")
                self._send_json({"id": chat_id, "messages": store().ai_messages(chat_id)})
            elif path == "/api/discover":
                apps = [a for a in cached("apps", 30, scan_apps) if a.get("exists", True)]
                self._send_json(discover.lookup(qs.get("q", [""])[0], groups.apply(apps, groups.read_state(store())),
                                                cached("services", 60, scan_services), store()))
            elif path == "/api/search":
                mode = qs.get("mode", ["name"])[0]
                if mode not in ("name", "desc"):
                    raise BadRequest("mode must be name or desc")
                apps = [a for a in cached("apps", 30, scan_apps) if a.get("exists", True)]
                self._send_json({"results": search.search(qs.get("q", [""])[0][:200], mode, apps,
                                                          cached("services", 60, scan_services), store())})
            elif path == "/api/frequent":
                try:
                    limit = int(qs.get("limit", ["10"])[0])
                except ValueError:
                    raise BadRequest("bad limit")
                known = {a["id"]: "app" for a in cached("apps", 30, scan_apps) if a.get("exists", True)}
                known.update({s["id"]: "service" for s in cached("services", 60, scan_services)})
                self._send_json({"items": usage.frequent(DATA_DIR, known, limit)})
            elif path == "/api/history-summary":
                self._send_json({"summaries": logwatch.summaries(DATA_DIR), "watching": logwatch.active_watches()})
            elif path == "/api/info":
                kind = qs.get("kind", ["app"])[0]
                target = self._target(kind, qs.get("id", [""])[0])
                self._send_json({"app": target,
                                 "details": get_details(target, kind, refresh=qs.get("refresh", ["0"])[0] == "1"),
                                 # Read-only and instant: the stored result of the last update check.
                                 "update": get_update_state().get(target["id"]) or {},
                                 # Only what an earlier "look up online" saved: opening the modal never uses the network.
                                 "web": cached_web_details(target, kind),
                                 "tracking": procs.process_match_for(target, load_settings()) if kind == "app" else None})
            else:
                self._send_json({"error": "not found"}, 404)
        except BadRequest as exc:
            self._send_json({"ok": False, "error": str(exc)}, exc.code)
        except ai.AIError as exc:
            self._send_json({"ok": False, "error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self._internal_error("request")

    def do_POST(self):
        if not self._guard(True):
            return
        path = urlparse(self.path).path
        try:
            payload = self._read_json(icons.MAX_UPLOAD_JSON_BYTES if path == "/api/icon-upload"
                                      else MAX_IMPORT_BYTES if path == "/api/import" else MAX_BODY_BYTES)
            if path == "/api/launch":
                kind = payload.get("kind") or "app"
                app_id = payload.get("id") or ""
                target = self._target(kind, app_id)
                if kind == "app" and target.get("exists") is False:
                    why = {"drive_offline": "drive offline", "file_missing": "file missing",
                           "command_not_found": "command not found"}.get(target.get("missing_reason"), "missing")
                    raise BadRequest(f"target missing: {target.get('target') or target['exec']} ({why})", 409)
                start_log_watch(target, "launch")  # before the process exists, so startup messages are caught
                if kind == "service":
                    result = run_command(["systemctl", "start", app_id], elevated=True)
                    if result["ok"]:
                        start_app_state(app_id, "service", pid=None)
                else:
                    result = start_app(app_id, target["exec"], target.get("workdir") or "")
                if result.get("ok"):
                    usage.record(DATA_DIR, app_id, kind, "launch")
                else:
                    logwatch.cancel_watch(app_id)
                self._send_json(result)
            elif path == "/api/stop":
                kind = payload.get("kind") or "app"
                app_id = payload.get("id") or ""
                self._target(kind, app_id)  # id must come from our own scan (it reaches systemctl)
                if kind == "service":
                    result = run_command(["systemctl", "stop", app_id], elevated=True)
                    if result["ok"]:
                        stop_app_state(app_id, "service")
                    self._send_json(result)
                else:
                    self._send_json(stop_app(app_id, force=payload.get("force") is True))
            elif path == "/api/icons":
                app_id = payload.get("id")
                icon = payload.get("icon", "")
                if not isinstance(app_id, str) or not app_id or not isinstance(icon, str) or len(icon) > 200:
                    raise BadRequest("bad id or icon")
                if not (find_target("app", app_id) or find_target("service", app_id)):
                    raise BadRequest(f"unknown target: {app_id}", 404)
                ov = set_icon_override(app_id, icon)          # "" resets to the app's own icon
                self._send_json({"ok": True, "overrides": icons.emoji_overrides(ov), "files": icons.file_override_ids(ov)})
            elif path == "/api/icon-upload":
                self._target("app", payload.get("id"))
                try:
                    entry = icons.store_upload(DATA_DIR, payload["id"], payload.get("data"))
                except ValueError as exc:
                    raise BadRequest(str(exc))
                ov = store().icon_set(payload["id"], entry)
                self._send_json({"ok": True, "overrides": icons.emoji_overrides(ov), "files": icons.file_override_ids(ov)})
            elif path == "/api/update":
                target = self._target("app", payload.get("id"))
                # Applying an update needs an explicit confirm; without it this is a read-only check.
                if payload.get("confirm") is True:
                    self._send_json(apply_update(target))
                else:
                    self._send_json(check_app_update(target))
            elif path == "/api/settings":
                # Only the keys present in the body change; everything else is left as stored.
                try:
                    clean = settings_store.validate_settings(payload)
                except ValueError as exc:
                    raise BadRequest(str(exc))
                stored = store().settings_apply(clean)
                self._send_json({"ok": True, "settings": settings_store.with_defaults(stored)})
            elif path == "/api/import":
                try:
                    result = backup.import_doc(store(), DATA_DIR, payload.get("doc"), replace=payload.get("replace") is True)
                except ValueError as exc:
                    raise BadRequest(str(exc))
                _scan_cache.clear()                      # groups / icons changed: rebuild the app list
                self._send_json(result)
            elif path == "/api/details-web":
                kind = payload.get("kind") or "app"
                target = self._target(kind, payload.get("id"))
                self._send_json({"ok": True, "web": lookup_web_details(target, kind)})
            elif path == "/api/details-override":
                # The one thing the user can add by hand: where to learn about an app (https only).
                target = self._target(payload.get("kind") or "app", payload.get("id"))
                homepage = payload.get("homepage") or ""
                if homepage and not details.https_url(homepage):
                    raise BadRequest("homepage must be an https:// URL")
                kind_key = payload.get("kind") or "app"
                store().homepage_set(target["id"], homepage.strip() if homepage else None)
                store().details_drop(f"{kind_key}:{target['id']}", f"web:{kind_key}:{target['id']}")
                self._send_json({"ok": True, "details": get_details(target, payload.get("kind") or "app", refresh=True)})
            elif path == "/api/associate":
                ids = payload.get("ids")
                if not isinstance(ids, list) or not ids or len(ids) > associate.BATCH or not all(isinstance(i, str) for i in ids):
                    raise BadRequest(f"ids must be a list of 1 to {associate.BATCH} app ids")
                apps_now, names = grouped_apps()
                ov = associate.overview(apps_now, names)
                self._send_json({"ok": True, **associate.suggest(ai_settings(), ov["ai_candidates"], ids, ov["allowed"])})
            elif path == "/api/ai/detect":
                self._send_json({"servers": ai.detect_local()})
            elif path == "/api/ai/test":
                self._send_json(ai.test(ai_settings()))
            elif path == "/api/ai/chat":
                s = ai_settings()
                if isinstance(payload.get("sources"), bool):
                    s = {**s, "ai_search_sources": payload["sources"]}
                chat_id = payload.get("chat_id")
                if chat_id is not None and (isinstance(chat_id, bool) or not isinstance(chat_id, int)):
                    raise BadRequest("bad chat_id")
                apps_ctx, services_ctx, listing, running = ai_context()
                self._send_json({"ok": True, **ai.chat(s, store(), payload.get("message"), chat_id, apps_ctx, services_ctx, listing, running)})
            elif path == "/api/ai/chat-delete":
                if isinstance(payload.get("id"), bool) or not isinstance(payload.get("id"), int):
                    raise BadRequest("bad id")
                store().ai_chat_delete(payload["id"])
                self._send_json({"ok": True})
            elif path == "/api/groups":
                apps = cached("apps", 30, scan_apps)
                action = payload.get("action")
                try:
                    if action == "create":
                        groups.create(store(), apps, payload.get("name"))
                    elif action == "rename":
                        groups.rename(store(), apps, payload.get("name"), payload.get("new_name"))
                    elif action == "delete":
                        groups.delete(store(), apps, payload.get("name"))
                    elif action == "move":
                        groups.move(store(), apps, payload.get("app_id"), payload.get("group"), create_missing=payload.get("create") is True)
                    else:
                        raise BadRequest("unknown action")
                except groups.GroupError as exc:
                    raise BadRequest(str(exc))
                self._send_json({"ok": True, "groups": groups.listing(apps, groups.read_state(store()))})
            elif path == "/api/rescan":
                # A drive plugged in (or a launcher restored) since the last scan comes back on re-scan.
                _scan_cache.clear()
                drives.clear_cache()
                self._send_json(apps_payload())
            elif path == "/api/check-updates":
                self._send_json(check_updates())
            else:
                self._send_json({"error": "not found"}, 404)
        except BadRequest as exc:
            self._send_json({"ok": False, "error": str(exc)}, exc.code)
        except ai.AIError as exc:
            self._send_json({"ok": False, "error": str(exc)}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self._internal_error("request")


if __name__ == "__main__":
    init_store()
    threading.Thread(target=update_scheduler, daemon=True, name="update-scheduler").start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[launcher] serving on http://{HOST}:{PORT}/", flush=True)
    server.serve_forever()
