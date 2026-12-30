"""Which drive does an app live on, and is its launcher target still there?

For every desktop entry we work out the *target* (the file or command that really runs),
whether it exists, which drive holds it, and, when it is missing, why:

  drive_offline    the drive it lives on is not mounted/attached
  file_missing     the drive is mounted (or it is the system drive) but the file is gone
  command_not_found  a bare command that is not on PATH

Read-only: this module never changes anything on disk.
"""

import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

SYSTEM_DRIVE_LABEL = "System drive"

# Mounts that are not "drives" (virtual, loop/snap, per-user plumbing).
PSEUDO_FS = {
    "proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "overlay", "squashfs", "cgroup", "cgroup2", "fusectl",
    "binfmt_misc", "securityfs", "bpf", "tracefs", "debugfs", "configfs", "efivarfs", "mqueue", "pstore",
    "autofs", "hugetlbfs", "ramfs", "rpc_pipefs", "nsfs", "selinuxfs",
}
SKIP_MOUNT_PREFIXES = ("/snap/", "/sys", "/proc", "/dev", "/run/snapd", "/var/lib/snapd", "/run/user",
                       "/run/lock", "/run/credentials")

SHELLS = {"sh", "bash", "dash", "zsh"}
WRAPPERS = {"env", "nohup", "setsid", "sudo", "exec", "time", "nice", "ionice", "stdbuf"}
VAR_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Typical removable / extra-disk mount locations: <root>/<user?>/<label>
REMOVABLE_PATTERNS = (
    (re.compile(r"^(/run/media/([^/]+)/([^/]+))(?:/|$)"), True),
    (re.compile(r"^(/media/([^/]+)/([^/]+))(?:/|$)"), True),
    (re.compile(r"^(/mnt/([^/]+))(?:/|$)"), False),
)

_CACHE_TTL = 5.0
_cache = {}


def clear_cache():
    _cache.clear()


def _cached(key, fn, ttl=_CACHE_TTL):
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = fn()
    _cache[key] = (now, value)
    return value


# --------------------------------------------------------------------------- mounts and labels

def _unescape_mount(s: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def _read_mounts(path="/proc/self/mountinfo"):
    """Real (non-virtual) mounts, longest mountpoint first."""
    mounts = []
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return mounts
    for line in lines:
        parts = line.split()
        if "-" not in parts:
            continue
        sep = parts.index("-")
        if sep < 5 or len(parts) < sep + 3:
            continue
        mountpoint = _unescape_mount(parts[4])
        fstype, source = parts[sep + 1], _unescape_mount(parts[sep + 2])
        if fstype in PSEUDO_FS or fstype.startswith("fuse."):
            continue
        if any(mountpoint == p.rstrip("/") or mountpoint.startswith(p.rstrip("/") + "/") for p in SKIP_MOUNT_PREFIXES):
            continue
        mounts.append({"mountpoint": mountpoint, "device": source, "fstype": fstype})
    mounts.sort(key=lambda m: -len(m["mountpoint"]))
    return mounts


def mounts():
    return _cached("mounts", _read_mounts)


def _read_labels():
    """device path (resolved) -> filesystem label."""
    out = {}
    try:
        entries = list(Path("/dev/disk/by-label").iterdir())
    except OSError:
        return out
    for e in entries:
        try:
            dev = os.path.realpath(e)
        except OSError:
            continue
        out[dev] = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), e.name)
    return out


def labels():
    return _cached("labels", _read_labels)


def _drive_for_mount(m) -> dict:
    mountpoint = m["mountpoint"]
    if mountpoint == "/":
        label = SYSTEM_DRIVE_LABEL
    else:
        label = labels().get(os.path.realpath(m["device"])) or os.path.basename(mountpoint.rstrip("/")) \
            or os.path.basename(m["device"])
    return {"id": mountpoint, "label": label, "mountpoint": mountpoint, "device": m["device"],
            "fstype": m["fstype"], "mounted": True}


def drive_for_existing(path: str) -> dict:
    """Drive holding an existing path (longest matching real mount)."""
    real = os.path.realpath(path)
    for m in mounts():
        mp = m["mountpoint"]
        if real == mp or real.startswith(mp.rstrip("/") + "/"):
            return _drive_for_mount(m)
    root = next((m for m in mounts() if m["mountpoint"] == "/"), None)
    return _drive_for_mount(root) if root else {
        "id": "/", "label": SYSTEM_DRIVE_LABEL, "mountpoint": "/", "device": None, "fstype": None, "mounted": True}


def drive_for_missing(path: str):
    """(drive, reason) for a path that does not exist."""
    mounted = {m["mountpoint"] for m in mounts()}
    me = os.environ.get("USER") or ""
    for pattern, has_user in REMOVABLE_PATTERNS:
        m = pattern.match(path)
        if not m:
            continue
        mountpoint = m.group(1)
        label = m.group(3) if has_user else m.group(2)
        if mountpoint in mounted:
            break      # mounted: the file itself is gone
        owner = m.group(2) if has_user and m.group(2) != me else None
        drive = {"id": mountpoint, "label": label, "mountpoint": mountpoint, "device": None,
                 "fstype": None, "mounted": False}
        if owner:
            drive["owner"] = owner
        return drive, "drive_offline"
    # nearest existing ancestor decides which mounted drive it was on
    probe = Path(path)
    while str(probe) not in ("/", "") and not probe.exists():
        probe = probe.parent
    return drive_for_existing(str(probe)), "file_missing"


# --------------------------------------------------------------------------- target resolution

def _split(exec_str: str):
    try:
        return shlex.split(exec_str)
    except ValueError:
        return exec_str.split()


def _first_abs_path(script: str):
    """The program an `sh -c` script starts with, if it is an absolute path. Paths further along (an output file,
    an argument) are not the program, so a missing one must not block the launch."""
    toks = _split(script or "")
    i = 0
    while i < len(toks) and (VAR_ASSIGN.match(toks[i]) or toks[i] == "exec"):
        i += 1
    if i < len(toks) and toks[i].startswith("/") and not re.search(r"[;|&`$()<>]", toks[i]):
        return toks[i]
    return None


def resolve_target(exec_str: str, workdir: str = "") -> dict:
    """What actually runs: {"kind": file|command|flatpak|snap|inline, "path"/"name": ...}."""
    toks = _split(re.sub(r"%[A-Za-z%]", "", exec_str or ""))
    i = 0
    while i < len(toks):
        t = toks[i]
        if VAR_ASSIGN.match(t):
            i += 1
            continue
        if os.path.basename(t) in WRAPPERS:
            i += 1
            while i < len(toks) and toks[i].startswith("-"):
                i += 1
            continue
        break
    if i >= len(toks):
        return {"kind": "inline", "path": None}
    t = toks[i]
    base = os.path.basename(t)
    rest = toks[i + 1:]

    if base in SHELLS:
        flag = next((j for j, a in enumerate(rest) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)  # -c, -lc, -ic ...
        if flag is not None:
            script = rest[flag + 1] if flag + 1 < len(rest) else ""
            path = _first_abs_path(script)
            return {"kind": "file", "path": path} if path else {"kind": "inline", "path": None}
        args = [a for a in rest if not a.startswith("-")]
        return _file_target(args[0], workdir) if args else {"kind": "inline", "path": None}
    if base == "flatpak" and "run" in rest:
        after = rest[rest.index("run") + 1:]
        app = next((a for a in after if not a.startswith("-") and "." in a), None)
        return {"kind": "flatpak", "name": app, "path": None}
    if base == "snap" and "run" in rest:
        after = rest[rest.index("run") + 1:]
        return {"kind": "snap", "name": next((a for a in after if not a.startswith("-")), None), "path": None}
    if "/" in t:
        return _file_target(t, workdir)
    found = shutil.which(t)
    return {"kind": "command", "name": t, "path": found}


def _file_target(path: str, workdir: str) -> dict:
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.normpath(os.path.join(workdir or os.getcwd(), path))
    return {"kind": "file", "path": path}


def _installed_flatpaks():
    def read():
        try:
            out = subprocess.run(["flatpak", "list", "--app", "--columns=application"],
                                 capture_output=True, text=True, timeout=20).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        return {ln.strip() for ln in out.splitlines() if ln.strip()}
    return _cached("flatpaks", read, ttl=60)


def annotate_app(app: dict) -> dict:
    """Copy of the app with target / exists / missing_reason / drive added."""
    target = resolve_target(app.get("exec", ""), app.get("workdir", ""))
    kind = target["kind"]
    path = target.get("path")
    exists, reason = True, None

    try_exec = app.get("try_exec") or ""
    if try_exec:
        te = try_exec if os.path.isabs(try_exec) else shutil.which(try_exec)
        if not te or not os.path.exists(te):
            target, kind = {"kind": "file" if os.path.isabs(try_exec) else "command",
                            "path": te or (try_exec if os.path.isabs(try_exec) else None),
                            "name": try_exec}, "file" if os.path.isabs(try_exec) else "command"
            path = target["path"]
            exists = False

    if exists:
        if kind == "file":
            exists = bool(path) and os.path.exists(path)
        elif kind == "command":
            exists = bool(path)
            if not exists:
                reason = "command_not_found"
        elif kind == "flatpak":
            installed = _installed_flatpaks()
            exists = installed is None or not target.get("name") or target["name"] in installed   # unknown => don't accuse
    if kind == "command" and not exists:
        drive, reason = drive_for_existing("/"), "command_not_found"
    elif exists:
        drive = drive_for_existing(path) if path else drive_for_existing("/")
    else:
        drive, why = drive_for_missing(path or "/")
        reason = reason or why
    out = dict(app)
    out.update({"target": path, "target_kind": kind, "exists": exists, "missing_reason": reason, "drive": drive})
    return out


def annotate(apps) -> list:
    return [annotate_app(a) for a in apps]


def summarize(apps) -> list:
    """One entry per drive that has apps, with counts. System drive first, then A-Z."""
    drives = {}
    for a in apps:
        d = a.get("drive")
        if not d:
            continue
        entry = drives.setdefault(d["id"], {**d, "app_count": 0, "missing_count": 0})
        entry["missing_count" if not a.get("exists", True) else "app_count"] += 1
    return sorted(drives.values(), key=lambda d: (d["id"] != "/", not d["mounted"], d["label"].lower()))
