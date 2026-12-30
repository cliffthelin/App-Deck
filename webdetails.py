"""App details, tier 2: what the public web pages say (only when the user asks).

Static pages only, no API keys:
  snap      https://snapcraft.io/<name>
  flatpak   https://flathub.org/apps/<app id>
  GitHub    README (raw.githubusercontent.com) + the releases Atom feed, when the app's homepage /
            contact / the link you saved is a github.com/<owner>/<repo> URL
  any       the homepage (or your saved link): its <title> and description meta tags
All text is untrusted: it is stored as plain text and only ever shown with textContent.
Nothing is invented: a page we cannot read is listed under "errors", not guessed at.
"""

import json
import re
import time
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import quote

import webfetch

MAX_PAGES = 4
DEADLINE_SECONDS = 45
MAX_DESC = 1200
README_LIMIT = 700
GITHUB_RE = re.compile(r"^https://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:[/#?].*)?$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


class _MetaParser(HTMLParser):
    """<title>, description / og: meta tags and JSON-LD blocks from an HTML page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta = {}
        self.ld = []
        self._in_title = False
        self._in_ld = False
        self._ld_buf = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            if key and a.get("content"):
                self.meta.setdefault(key, a["content"])
        elif tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in_ld, self._ld_buf = True, []

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script" and self._in_ld:
            self._in_ld = False
            try:
                self.ld.append(json.loads("".join(self._ld_buf)))
            except ValueError:
                pass

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self._in_ld:
            self._ld_buf.append(data)


def _clean(text, limit=MAX_DESC):
    text = " ".join((text or "").split())
    return text[:limit] if text else None


def parse_page(html: str) -> dict:
    p = _MetaParser()
    try:
        p.feed(html[:600_000])
    except Exception:       # malformed HTML must never break a lookup
        pass
    desc = p.meta.get("og:description") or p.meta.get("description") or p.meta.get("twitter:description")
    title = p.meta.get("og:title") or p.title
    ld_desc = version = None
    for block in p.ld:
        for item in (block if isinstance(block, list) else [block]):
            if isinstance(item, dict):
                ld_desc = ld_desc or item.get("description")
                version = version or item.get("softwareVersion")
    return {"title": _clean(title, 200), "description": _clean(desc or ld_desc), "version": _clean(str(version) if version else None, 60)}


def github_repo(url):
    m = GITHUB_RE.match(url or "")
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    return None if owner.lower() in ("sponsors", "orgs", "topics", "marketplace", "settings") else (owner, repo)


def readme_excerpt(md: str, limit: int = README_LIMIT):
    """First readable paragraph(s) of a README as plain text: no badges, images, HTML, code or tables."""
    paras, buf, in_code = [], [], False
    for raw in (md or "").splitlines():
        s = raw.strip()
        if s.startswith("```") or s.startswith("~~~"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if not s:
            if buf:
                paras.append(" ".join(buf))
                buf = []
            continue
        if s.startswith(("#", "<", "|", "---", "===", ">", "- [", "* [")) or re.fullmatch(r"[-=_*\s]+", s):
            if buf:
                paras.append(" ".join(buf))
                buf = []
            continue
        s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
        s = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", s)      # badge links
        s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
        s = re.sub(r"[*_`]+", "", s).strip()
        if s:
            buf.append(s)
    if buf:
        paras.append(" ".join(buf))
    out, total = [], 0
    for p in paras:
        if len(p) < 30:
            continue
        out.append(p)
        total += len(p)
        if total >= limit:
            break
    text = "\n\n".join(out)
    return text[:limit + 200] if text else None


def parse_releases(atom: str):
    """Newest release from a GitHub releases.atom feed: {version, title, date, url} or None."""
    try:
        root = ET.fromstring(atom)
    except ET.ParseError:
        return None
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entry = root.find("a:entry", ns)
    if entry is None:
        return None
    link = entry.find("a:link", ns)
    href = link.get("href") if link is not None else None
    tag = (href or "").rsplit("/tag/", 1)[-1] if href and "/tag/" in href else None
    title = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
    updated = (entry.findtext("a:updated", default="", namespaces=ns) or "").strip()
    return {"version": tag or title or None, "title": _clean(title, 200), "date": updated[:10] or None,
            "url": href if href and href.startswith("https://github.com/") else None}


def lookup(origin: dict, details: dict, user_homepage=None) -> dict:
    """Read the public pages for this app. `details` is the tier-1 result (homepage/contact/...)."""
    started = time.time()
    pages, errors = [], []
    wanted = []
    pkg = origin.get("package")
    if origin.get("type") == "snap" and pkg and NAME_RE.match(pkg):
        wanted.append(("snapcraft.io page", f"https://snapcraft.io/{quote(pkg)}"))
    elif origin.get("type") == "flatpak" and pkg and NAME_RE.match(pkg):
        wanted.append(("Flathub page", f"https://flathub.org/apps/{quote(pkg)}"))
    seen = {u for _, u in wanted}
    for label, url in (("your saved link", user_homepage), ("project homepage", details.get("homepage"))):
        if url and url not in seen and url.startswith("https://"):
            wanted.append((label, url))
            seen.add(url)

    repo = next((r for r in (github_repo(u) for u in (user_homepage, details.get("homepage"), details.get("contact"))) if r), None)

    for label, url in wanted[:MAX_PAGES]:
        if time.time() - started > DEADLINE_SECONDS:
            errors.append("stopped early: taking too long")
            break
        if github_repo(url):
            continue          # the README/releases below say more than a GitHub page's meta tags
        try:
            got = webfetch.fetch(url)
            meta = parse_page(got["text"])
            pages.append({"label": label, "url": got["url"], **meta})
        except webfetch.FetchError as exc:
            errors.append(f"{label} ({url}): {exc}")

    readme = release = None
    if repo:
        owner, name = repo
        try:
            got = webfetch.fetch(f"https://raw.githubusercontent.com/{owner}/{name}/HEAD/README.md", accept="text/plain,text/markdown,*/*;q=0.5")
            ex = readme_excerpt(got["text"])
            if ex:
                readme = {"url": f"https://github.com/{owner}/{name}#readme", "excerpt": ex}
        except webfetch.FetchError as exc:
            errors.append(f"README of github.com/{owner}/{name}: {exc}")
        if time.time() - started <= DEADLINE_SECONDS:
            try:
                got = webfetch.fetch(f"https://github.com/{owner}/{name}/releases.atom", accept="application/atom+xml,*/*;q=0.5")
                release = parse_releases(got["text"])
                if release and not release["url"]:
                    release["url"] = f"https://github.com/{owner}/{name}/releases"
            except webfetch.FetchError as exc:
                errors.append(f"releases of github.com/{owner}/{name}: {exc}")

    return {"pages": pages, "readme": readme, "release": release,
            "github": f"{repo[0]}/{repo[1]}" if repo else None, "errors": errors, "fetched_at": time.time()}
