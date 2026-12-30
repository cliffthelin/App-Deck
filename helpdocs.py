"""The training documents (docs/*.md) that the Help page opens.

Only files directly inside docs/ whose name is two digits, a dash and a lowercase slug (01-detect-the-machine) are ever served,
symlinks are refused, and the page shows them as plain text through a small safe renderer (never as HTML).
"""

import re
from pathlib import Path

DOCS_DIR = Path(__file__).resolve().parent / "docs"
NAME_RE = re.compile(r"[0-9]{2}-[a-z0-9-]{1,60}")
MAX_BYTES = 200_000


def _text(path: Path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip() or fallback
    return fallback


def _summary(text: str) -> str:
    """The first plain sentence after the title (blockquote lines count: a document opens with a one-line promise)."""
    for line in text.splitlines():
        s = line.strip().lstrip(">").strip()
        if s and not s.startswith(("#", "|", "-", "`", "*", "1.")):
            return s[:220]
    return ""


def listing() -> list:
    out = []
    for path in sorted(DOCS_DIR.glob("*.md")):
        if not NAME_RE.fullmatch(path.stem):
            continue
        text = _text(path)
        if text is not None:
            out.append({"name": path.stem, "title": _title(text, path.stem), "summary": _summary(text)})
    return out


def read(name: str):
    """{name, title, markdown} for one document, or None when the name is not a document."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        return None
    text = _text(DOCS_DIR / f"{name}.md")
    return None if text is None else {"name": name, "title": _title(text, name), "markdown": text}
