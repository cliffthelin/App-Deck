"""Privacy audit of the files that would be published: none of them may contain this computer's own identity or any secret.

It looks the identity up at run time (so the test names nobody and works on any machine): the user name, the home folder, the host
name, the label of every mounted drive, and the id of every installed app. It reads the files git would publish (or, outside git, every file
except the usual private ones). Read-only."""
import getpass, os, re, socket, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scan  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:300]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


PRIVATE_DIRS = {"data", "collab", "__pycache__", ".git"}


def published_files():
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, timeout=30)
        if out.returncode == 0 and out.stdout.strip():
            return [ROOT / p for p in out.stdout.splitlines() if (ROOT / p).is_file()]
    except (OSError, subprocess.SubprocessError):
        pass
    return [p for p in ROOT.rglob("*") if p.is_file() and not (set(p.relative_to(ROOT).parts) & PRIVATE_DIRS) and not p.name.startswith("HANDOFF")]


files = published_files()
texts = {}
for f in files:
    try:
        texts[f] = f.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        pass                                                      # binary files carry no text to search
check("there are files to audit", len(texts) >= 20, len(texts))
check("no private folder is among the published files", not any(set(f.relative_to(ROOT).parts) & PRIVATE_DIRS for f in texts), [str(f) for f in texts if set(f.relative_to(ROOT).parts) & PRIVATE_DIRS][:3])
check("no database, key or environment file is published", not any(f.suffix in (".sqlite", ".db", ".pem", ".key") or f.name.startswith(".env") for f in texts))


def whole_word(word):
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])", re.IGNORECASE)


def hits(pattern):
    found = []
    for f, t in texts.items():
        m = pattern.search(t)
        if m:
            found.append(f"{f.relative_to(ROOT)}: …{t[max(m.start() - 25, 0): m.end() + 25]!r}")
    return found


identity = {"user name": getpass.getuser(), "home folder": str(Path.home()), "host name": socket.gethostname()}
for label, value in identity.items():
    if value and len(value) >= 3:
        check(f"no file contains this computer's {label}", not hits(whole_word(value)), hits(whole_word(value))[:3])

labels = set()
for base in ("/run/media", "/media", "/mnt"):
    p = Path(base)
    try:
        owners = list(p.iterdir()) if p.is_dir() else []
    except OSError:
        owners = []
    for owner in owners:
        if base == "/mnt":
            labels.add(owner.name)
            continue
        try:                                                      # another user's folder may be unreadable: skip just that one
            labels.update(c.name for c in owner.iterdir() if owner.is_dir())
        except OSError:
            pass
# A label that is a plain lowercase word ("files", "backup") cannot be told apart from ordinary text; anything with a capital, a digit or
# punctuation is specific enough to look for, exactly as spelled.
labels = {l for l in labels if len(l) >= 3 and not l.isalpha() or (len(l) >= 3 and l != l.lower())}
if labels:
    bad = {}
    for l in labels:
        pat = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(l) + r"(?![A-Za-z0-9_])")
        found = hits(pat)
        if found:
            bad[l] = found[:1]
    check("no file names any of this computer's specific drive labels", not bad, bad)
else:
    print("SKIP drive labels (no specific label to look for)")

# An app id with a separator (org.example.App, some-app, name_name) is specific; a bare word ("baseline") is also ordinary text.
ids = {p.stem for d in scan.default_app_dirs() if d.is_dir() for p in d.glob("*.desktop") if len(p.stem) >= 8 and re.search(r"[._-]", p.stem)}
bad = {i: hits(whole_word(i)) for i in ids}
bad = {k: v[:1] for k, v in bad.items() if v}
check("no file names an installed app by its desktop-entry id", not bad, bad)

SECRETS = re.compile(r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{16,}|gho_[A-Za-z0-9]{16,}|xox[bp]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{12,}|BEGIN (RSA|OPENSSH|EC|PRIVATE) )")
check("no file contains a key or token", not hits(SECRETS), hits(SECRETS)[:3])
MAC = re.compile(r"(?<![0-9A-Fa-f:])([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
check("no file contains a network hardware address", not hits(MAC), hits(MAC)[:3])

if fails:
    print("\nFAILED: " + "; ".join(fails))
    sys.exit(1)
print("\nALL PASSED")
