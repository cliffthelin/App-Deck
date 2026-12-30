"""Detect what this computer has, so the launcher (or a rebuild of it) knows what it can rely on. Deterministic, read-only.

Every probe is a small function that reads a file or runs one harmless command and returns a check:
  {"id", "title", "status": ok | info | warn | missing, "detail", "fix"}
Nothing here writes outside a throwaway temp file in the data folder, installs anything or contacts the internet. The report is
for the person at this screen: the home folder is shown as "~" and no host or user name is printed, so it can be pasted into an
issue. What no rule can place (apps without a clear group) is listed under "needs_judgment" with the evidence an assistant would
need; associate.py is the only place that hands such items to a model.

    python3 detect.py          a text report          python3 detect.py --json     the same as JSON
"""

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # sibling modules, even under `python -I`
import ai  # noqa: E402
import scan  # noqa: E402

HOME = str(Path.home())
MIN_PYTHON = (3, 10)
CMD_TIMEOUT = 15
STATUS_ORDER = {"missing": 0, "warn": 1, "info": 2, "ok": 3}


def _mask(text: str) -> str:
    return text.replace(HOME, "~")


def _run(argv, timeout=CMD_TIMEOUT):
    """(returncode, stdout) or (None, "") when the command is absent or hangs."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return None, ""


def _check(cid, title, status, detail="", fix=""):
    return {"id": cid, "title": title, "status": status, "detail": _mask(detail), "fix": fix}


# --------------------------------------------------------------------------- the probes

def check_python():
    v = sys.version_info
    ok = (v.major, v.minor) >= MIN_PYTHON
    return _check("python", "Python (standard library only, nothing to install)", "ok" if ok else "warn", f"Python {v.major}.{v.minor}.{v.micro}",
                  "" if ok else f"Use Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer.")


def check_system():
    pretty = ""
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                pretty = line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    desktop = os.environ.get("XDG_CURRENT_DESKTOP") or "unknown desktop"
    session = os.environ.get("XDG_SESSION_TYPE") or "unknown session type"
    if not pretty:
        return _check("system", "Operating system", "warn", f"{desktop}, {session}; /etc/os-release is not readable",
                      "The launcher targets Linux desktops that follow the freedesktop standards.")
    return _check("system", "Operating system", "ok", f"{pretty}; {desktop}; {session}")


def check_desktop_entries(scanned_dirs):
    """Where apps are listed: every folder the freedesktop rule names, how many entries it holds, and whether the launcher reads it."""
    scanned = {Path(p) for p in scanned_dirs}
    lines, total, unread = [], 0, []
    for d in scan.default_app_dirs():
        n = len(list(d.glob("*.desktop"))) if d.is_dir() else None
        if n:
            total += n
            lines.append(f"{d}: {n} entries" + ("" if d in scanned else "  (NOT read by the launcher)"))
            if d not in scanned:
                unread.append(d)
    if not total:
        return _check("desktop_entries", "App list (desktop entries)", "missing", "no .desktop files found in any standard folder",
                      "Install a desktop environment or point LAUNCHER_APP_DIRS at the folder(s) that hold your .desktop files.")
    if unread:
        return _check("desktop_entries", "App list (desktop entries)", "warn", "\n".join(lines),
                      "Some folders hold apps the launcher is not reading. Unset LAUNCHER_APP_DIRS, or add those folders to it.")
    return _check("desktop_entries", "App list (desktop entries)", "ok", "\n".join(lines))


def check_package_sources():
    """Which package systems exist, because 'where did this app come from' is answered from their own local data."""
    found, absent = [], []
    if shutil.which("dpkg-query"):
        rc, out = _run(["dpkg-query", "-W", "-f=${Package}\\n"])
        found.append(f"deb packages (dpkg): {len(out.split()) if rc == 0 else '?'} installed")
    else:
        absent.append("dpkg")
    if shutil.which("snap"):
        rc, out = _run(["snap", "list"])
        found.append(f"snaps: {max(len(out.splitlines()) - 1, 0) if rc == 0 else '?'} installed")
    else:
        absent.append("snap")
    if shutil.which("flatpak"):
        rc, out = _run(["flatpak", "list", "--app", "--columns=application"])
        found.append(f"flatpaks: {len(out.split()) if rc == 0 else '?'} installed")
    else:
        absent.append("flatpak")
    if not found:
        return _check("package_sources", "Package systems", "missing", "none of dpkg, snap or flatpak is installed",
                      "App details will only show what each .desktop file says; where an app came from stays unknown.")
    detail = "\n".join(found) + (f"\nnot present: {', '.join(absent)}" if absent else "")
    return _check("package_sources", "Package systems", "ok", detail)


def check_services():
    if not shutil.which("systemctl"):
        return _check("services", "System services (systemd)", "missing", "systemctl is not installed",
                      "The Services section stays empty without systemd; apps still work.")
    n = len(scan.scan_services())
    return _check("services", "System services (systemd)", "ok" if n else "warn", f"{n} enabled services found",
                  "" if n else "systemctl answered but listed no enabled services.")


def check_journal():
    if not shutil.which("journalctl"):
        return _check("journal", "System log (journalctl)", "missing", "journalctl is not installed",
                      "Per-app log watching needs the systemd journal; the rest works without it.")
    rc, _ = _run(["journalctl", "-n", "1", "--no-pager", "-q"])
    if rc == 0:
        return _check("journal", "System log (journalctl)", "ok", "the journal is readable by this user")
    return _check("journal", "System log (journalctl)", "warn", "journalctl ran but this user cannot read the journal",
                  "Add this user to the systemd-journal (or adm) group, then log in again. Log watching shows nothing until then.")


def check_processes():
    try:
        n = sum(1 for p in Path("/proc").iterdir() if p.name.isdigit())
    except OSError:
        return _check("processes", "Running programs (/proc)", "missing", "/proc is not readable",
                      "Power buttons cannot show what is running without /proc.")
    return _check("processes", "Running programs (/proc)", "ok", f"{n} processes visible")


def check_mounts():
    """Drives: how many volumes are mounted and how many look removable. Labels are read at run time, never printed here."""
    try:
        points = [line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines() if len(line.split()) > 4]
    except OSError:
        return _check("mounts", "Drives (mount table)", "warn", "/proc/self/mountinfo is not readable",
                      "Group-by-drive and the Missing page cannot tell which drive an app lives on.")
    removable = [p for p in points if p.startswith(("/run/media/", "/media/"))]
    return _check("mounts", "Drives (mount table)", "ok", f"{len(points)} mount points; {len(removable)} under /run/media or /media (removable style)")


def check_icons():
    bases = [Path("/usr/share/icons"), Path.home() / ".local/share/icons", Path("/usr/share/pixmaps")]
    have = [b for b in bases if b.is_dir()]
    if not have:
        return _check("icons", "Icon themes", "warn", "no icon folders found", "Apps without an icon fall back to an emoji tile.")
    return _check("icons", "Icon themes", "ok", "\n".join(f"{b}: {len(list(b.iterdir()))} entries" for b in have))


def check_data_dir(data_dir):
    d = Path(data_dir)
    sql = f"SQLite {sqlite3.sqlite_version}"
    try:
        d.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=d, prefix=".detect-"):
            pass
        free = shutil.disk_usage(d).free // (1024 * 1024)
    except OSError as exc:
        return _check("data_dir", "Data folder", "missing", f"{d} is not writable ({exc.strerror or exc})",
                      "Choose a writable folder with LAUNCHER_DATA_DIR. Everything the launcher remembers lives there.")
    return _check("data_dir", "Data folder", "ok", f"{d} is writable; {free} MB free; {sql}")


def check_model_servers():
    """Loopback only: which model servers answer on their usual ports. Nothing is asked of them but their model list."""
    found = ai.detect_local()
    if not found:
        return _check("model_servers", "Model servers on this computer", "info", "none answering on the usual ports",
                      "Optional. Start one (llama.cpp, LM Studio, Ollama, ...) or use the Claude subscription in Settings > Assistant.")
    lines = [f"{s['label']}: {len(s['models'])} model(s) at {s['base_url']}" for s in found]
    if any(s["label"] == "Ollama" for s in found):
        lines.append("note: Ollama loads a model into memory when first asked, which can use a lot of memory.")
    return _check("model_servers", "Model servers on this computer", "ok", "\n".join(lines))


def check_claude_cli():
    path = shutil.which("claude")
    if not path:
        return _check("claude_cli", "Claude command-line tool", "info", "not found", "Optional: it lets the assistant use a Claude subscription (no API key).")
    return _check("claude_cli", "Claude command-line tool", "ok", f"found at {path}")


def check_port(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        busy = s.connect_ex(("127.0.0.1", port)) == 0
    return _check("port", f"Port {port}", "info", "in use (the launcher is probably already running)" if busy else "free",
                  "" if busy else "Start the launcher with: python3 server.py")


# --------------------------------------------------------------------------- the report

def run(scanned_dirs=None, data_dir=None, port=None, needs_judgment=None) -> dict:
    scanned = scanned_dirs if scanned_dirs is not None else scan.default_app_dirs()
    data = data_dir or os.environ.get("LAUNCHER_DATA_DIR") or Path(__file__).resolve().parent / "data"
    port = port or int(os.environ.get("LAUNCHER_PORT", "8000"))
    checks = [check_python(), check_system(), check_desktop_entries(scanned), check_package_sources(), check_services(), check_journal(),
              check_processes(), check_mounts(), check_icons(), check_data_dir(data), check_model_servers(), check_claude_cli(), check_port(port)]
    summary = {k: sum(1 for c in checks if c["status"] == k) for k in STATUS_ORDER}
    return {"checks": checks, "summary": summary, "needs_judgment": needs_judgment}


def to_text(report: dict) -> str:
    mark = {"ok": "[ok]     ", "info": "[info]   ", "warn": "[warn]   ", "missing": "[MISSING]"}
    out = []
    for c in report["checks"]:
        out.append(f"{mark[c['status']]} {c['title']}")
        out += [f"           {line}" for line in c["detail"].splitlines()]
        if c["fix"]:
            out.append(f"           -> {c['fix']}")
    s = report["summary"]
    out.append(f"\n{s['ok']} ok, {s['info']} info, {s['warn']} to look at, {s['missing']} missing")
    nj = report.get("needs_judgment")
    if nj is not None:
        out.append(f"{nj['count']} app(s) have no clear group: {len(nj['rule'])} a rule can place, {len(nj['ai_candidates'])} need the assistant")
    return "\n".join(out)


def main(argv):
    apps = scan.scan_apps(scan.default_app_dirs())
    import associate                       # local import: associate needs the assistant module, the probes above do not
    names = sorted({a.get("category") or associate.FALLBACK for a in apps})
    report = run(needs_judgment=associate.overview(apps, names))
    print(json.dumps(report, indent=2) if "--json" in argv else to_text(report))
    return 1 if report["summary"]["missing"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
