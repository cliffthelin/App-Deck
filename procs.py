"""Which of the user's processes belong to an app, and how to stop them safely.

Matching is deliberately conservative: an app is recognised by its own program name (the process name,
the program file name, or the script it runs through an interpreter), never because some other process
happens to mention it, and never by a name so generic that it would claim unrelated processes
(`sleep`, `cat`, `bash`, `python3` ...). For those the app is marked "untracked": the launcher does not
guess, and says so; you can still set a name for it in Settings.

Stopping never uses pkill/killall. It re-reads /proc at the moment you confirm, signals only the
matched pids of YOUR user, and refuses outright when a pid is pid 1, this server or one of its parents,
a session-critical program, or when the match is suspiciously large.
"""

import os
import re
import signal
import time
from pathlib import Path

import drives

MIN_NAME_LENGTH = 3
MAX_MATCHED_PIDS = 40
STOP_WAIT_SECONDS = 3.0

SHELLS_AND_INTERPRETERS = {
    "sh", "bash", "dash", "zsh", "fish", "env", "python", "python3", "node", "nodejs", "java", "perl", "ruby", "php",
    "deno", "bun", "lua", "wish", "tclsh", "pwsh", "powershell",
}
# Programs far too common to identify one app. A name from this set is never matched or stopped on its own.
GENERIC_TOOLS = {
    "sleep", "cat", "tail", "head", "echo", "ls", "true", "false", "yes", "watch", "timeout", "tee", "sort", "grep", "sed",
    "awk", "find", "xargs", "cp", "mv", "rm", "mkdir", "touch", "stat", "dd", "tar", "gzip", "ssh", "scp", "rsync", "curl",
    "wget", "git", "make", "uv", "pip", "pip3", "npm", "npx", "yarn", "pnpm", "cargo", "go", "dotnet", "mono", "wine",
    "flatpak", "snap", "snapd", "sudo", "su", "xdg-open", "gio", "systemctl", "run", "start", "launch", "main", "exec",
    "nohup", "setsid", "script", "terminal", "term", "app", "code-server",
}
# Session-critical programs: matched or not, they are never signalled by this launcher.
PROTECTED = {
    "gnome-shell", "gnome-session", "gnome-session-binary", "gnome-session-ctl", "xorg", "xwayland", "xfce4-session",
    "xfce4-panel", "xfwm4", "systemd", "dbus-daemon", "dbus-broker", "pipewire", "pipewire-pulse", "wireplumber",
    "pulseaudio", "ssh-agent", "gdm", "gdm3", "gdm-session-worker", "login", "sshd", "opencode", "claude", "openbox",
    "mutter", "kwin_wayland", "kwin_x11", "plasmashell", "gnome-keyring-daemon", "polkitd", "networkmanager",
}
DENYLIST = SHELLS_AND_INTERPRETERS | GENERIC_TOOLS | PROTECTED


def is_generic(name: str) -> bool:
    n = (name or "").strip().lower()
    return len(n) < MIN_NAME_LENGTH or n in DENYLIST


# --------------------------------------------------------------------------- reading /proc

def _proc_info(pid: int):
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes().decode("utf-8", "replace")
        close = stat.rfind(")")
        comm = stat[stat.find("(") + 1:close].strip()[:15]
        tail = stat[close + 1:].split()
        raw = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        uid = int(Path(f"/proc/{pid}/status").read_text().split("Uid:")[1].split()[0])
        return {"pid": pid, "ppid": int(tail[1]) if len(tail) > 1 else 0, "state": tail[0] if tail else "?",
                "comm": comm, "argv": [a for a in raw if a], "uid": uid}
    except (OSError, ValueError, IndexError):
        return None


def proc_scan() -> list:
    """All live processes owned by the current user (one scan)."""
    out = []
    try:
        pids = sorted(int(e) for e in os.listdir("/proc") if e.isdigit())
    except OSError:
        return out
    me = os.getuid()
    for pid in pids:
        if pid <= 1:
            continue
        info = _proc_info(pid)
        if info and info["uid"] == me and info["state"] != "Z":
            out.append(info)
    return out


def _base(path: str) -> str:
    return os.path.basename(path or "").lower()


def _candidate_names(p: dict):
    """The names one process answers to: its process name, its program, and (for interpreters) its script."""
    names = {(p.get("comm") or "").lower()}
    argv = p.get("argv") or []
    if argv:
        first = _base(argv[0])
        names.add(first)
        if first in SHELLS_AND_INTERPRETERS:
            script = next((a for a in argv[1:] if not a.startswith("-")), None)
            if script:
                names.add(_base(script))
    return {n for n in names if n}


# --------------------------------------------------------------------------- matching

def match_pids(spec: dict, procs: list) -> list:
    """Live processes that belong to this app. [] when the app is untracked or has no usable name."""
    if not spec or spec.get("untracked"):
        return []
    names = {n.strip().lower() for n in (spec.get("names") or []) if n and not is_generic(n)}
    contains = {c for c in (spec.get("cmdline_contains") or []) if c and len(c) >= MIN_NAME_LENGTH and c.lower() not in PROTECTED}
    if not names and not contains:
        return []
    hits = []
    for p in procs:
        if _candidate_names(p) & names:
            hits.append(p)
        elif contains and any(a == c or a.endswith("/" + c) for a in (p.get("argv") or []) for c in contains):
            hits.append(p)
    return hits


def _interpreter_script(exec_str: str):
    """The script/jar an interpreter command runs (python3 x.py, node app.js, java -jar a.jar), lower-cased, or None."""
    import shlex
    try:
        toks = shlex.split(re.sub(r"%[A-Za-z%]", "", exec_str))
    except ValueError:
        return None
    i = 0
    while i < len(toks) and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[i]) or _base(toks[i]) in ("env", "nohup", "setsid")):
        i += 1
    if i >= len(toks) or _base(toks[i]) not in SHELLS_AND_INTERPRETERS:
        return None
    rest = toks[i + 1:]
    if "-jar" in rest and rest.index("-jar") + 1 < len(rest):
        return _base(rest[rest.index("-jar") + 1])
    script = next((a for a in rest if not a.startswith("-")), None)
    return _base(script) if script and ("/" in script or "." in script) else None


def default_match_spec(app: dict) -> dict:
    """How to recognise this app, worked out from what it runs. Marked untracked when no safe name exists."""
    exec_str = app.get("exec") or ""
    target = drives.resolve_target(exec_str, app.get("workdir", ""))
    kind = target.get("kind")
    names, contains, reason = [], [], ""
    if kind == "flatpak" and target.get("name"):
        contains = [target["name"]]
    elif kind == "snap" and target.get("name"):
        names = [target["name"]]
    elif kind in ("file", "command") and (target.get("path") or target.get("name")):
        names = [_base(target.get("path") or target.get("name"))]
        if names[0] in SHELLS_AND_INTERPRETERS:          # python3 /opt/app/main.py -> follow the script, not the interpreter
            script = _interpreter_script(exec_str)
            if script:
                names = [script]
    else:
        reason = "it runs an inline shell command, so there is no program name to follow"
    if app.get("wm_class"):
        wm = app["wm_class"].lower()
        if wm not in names:
            names.append(wm)
    usable = [n for n in names if not is_generic(n)]
    if not usable and not contains:
        reason = reason or f"its program name ({', '.join(names) or 'none'}) is too generic to match safely"
        return {"names": names, "cmdline_contains": [], "untracked": True, "reason": reason}
    return {"names": usable, "cmdline_contains": contains, "untracked": False, "reason": ""}


_default_cache = {}


def process_match_for(app: dict, settings: dict | None = None) -> dict:
    """The stored spec for this app (from Settings) or the one derived from what it runs (cached for a minute:
    the status poll asks for every app every few seconds)."""
    spec = ((settings or {}).get("process_match") or {}).get(app["id"])
    if isinstance(spec, dict) and (spec.get("names") or spec.get("cmdline_contains") or spec.get("untracked")):
        return spec          # an all-empty spec is what "Reset" saves: fall through to the derived default
    key = (app["id"], app.get("exec"), app.get("wm_class"))
    hit = _default_cache.get(key)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    spec = default_match_spec(app)
    _default_cache[key] = (time.monotonic(), spec)
    return spec


# --------------------------------------------------------------------------- stopping

def _ancestors(pid: int) -> set:
    """This process and its parent chain: never to be signalled."""
    chain, seen = set(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        chain.add(pid)
        info = _proc_info(pid)
        pid = info["ppid"] if info else 0
    return chain


def _alive(pid: int) -> bool:
    info = _proc_info(pid)
    return bool(info) and info["state"] != "Z"


def stop_matching(spec: dict, force: bool = False, procs: list | None = None) -> dict:
    """SIGTERM (or, after an explicit confirm, SIGKILL) the user's processes that match `spec`.

    Returns {"ok", "stopped", "signalled": [...], "remaining": [...], "error"}. Never raises."""
    if not spec or spec.get("untracked"):
        return {"ok": False, "stopped": False, "signalled": [], "remaining": [],
                "error": "can't tell which processes belong to this app: set a process name for it in Settings"}
    procs = procs if procs is not None else proc_scan()          # read /proc now, not at some earlier poll
    hits = match_pids(spec, procs)
    if not hits:
        return {"ok": True, "stopped": True, "signalled": [], "remaining": [], "error": ""}
    if len(hits) > MAX_MATCHED_PIDS:
        return {"ok": False, "stopped": False, "signalled": [], "remaining": [p["pid"] for p in hits][:10],
                "error": f"the name matches {len(hits)} processes, which is too many to be one app; refusing"}
    protected_pids = _ancestors(os.getpid())
    for p in hits:
        if p["pid"] in protected_pids:
            return {"ok": False, "stopped": False, "signalled": [], "remaining": [p["pid"]],
                    "error": "one of the matching processes is this launcher or one of its parents; refusing"}
        if _candidate_names(p) & PROTECTED:
            return {"ok": False, "stopped": False, "signalled": [], "remaining": [p["pid"]],
                    "error": f"'{p['comm']}' is a session-critical program; refusing"}
    sig = signal.SIGKILL if force else signal.SIGTERM
    signalled = []
    for p in hits:
        try:
            os.kill(p["pid"], sig)
            signalled.append(p["pid"])
        except ProcessLookupError:
            continue
        except PermissionError as exc:
            return {"ok": False, "stopped": False, "signalled": signalled, "remaining": [p["pid"]], "error": str(exc)}
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    remaining = signalled
    while remaining and time.monotonic() < deadline:
        remaining = [pid for pid in remaining if _alive(pid)]
        if remaining:
            time.sleep(0.1)
    return {"ok": True, "stopped": not remaining, "signalled": signalled, "remaining": remaining,
            "error": "" if not remaining else f"{len(remaining)} process(es) still running after {STOP_WAIT_SECONDS:.0f}s"}
