"""Searching what is installed (apps and services). Pure and local: no network, nothing intelligent.

  mode "name"  the app's name only
  mode "desc"  its name, the one-line description, keywords, generic name, categories, and any description
               the launcher already read for it (the details cache)

Every word you type must be found somewhere in the chosen fields (so "pdf edit" needs both). Matches are ranked:
a word that starts the name beats a word inside it, which beats a description hit.
"""

import json
import re
import time

MAX_TOKENS = 8
_details_cache = {"at": 0.0, "texts": {}}


def tokens(query: str) -> list:
    return re.findall(r"[a-z0-9][a-z0-9+._-]*", (query or "").lower())[:MAX_TOKENS]


def _details_texts(store) -> dict:
    """id -> the summary/description the launcher has already read for it (cached for 30 s)."""
    if time.monotonic() - _details_cache["at"] < 30:
        return _details_cache["texts"]
    texts = {}
    try:
        for key, data in store.query("SELECT cache_key, data FROM details_cache WHERE cache_key LIKE 'app:%' OR cache_key LIKE 'service:%'"):
            try:
                d = json.loads(data)
            except ValueError:
                continue
            texts[key.split(":", 1)[1]] = " ".join(x for x in (d.get("summary"), d.get("description")) if x)
    except Exception:
        pass
    _details_cache.update(at=time.monotonic(), texts=texts)
    return texts


def _fields(item: dict, kind: str, details: dict) -> dict:
    name = item.get("name") or item["id"]
    if kind == "service":
        name = re.sub(r"\.service$", "", name)
    return {
        "name": name.lower(),
        "id": item["id"].lower(),
        "generic": (item.get("generic_name") or "").lower(),
        "keywords": (item.get("keywords") or "").replace(";", " ").lower(),
        "comment": (item.get("comment") or "").lower(),
        "categories": " ".join(item.get("categories") or []).lower(),
        "details": (details.get(item["id"]) or "").lower(),
    }


def _word_score(word: str, text: str, exact: float, prefix: float, inside: float) -> float:
    if not text:
        return 0.0
    if re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text):
        return exact
    if re.search(rf"(?<![a-z0-9]){re.escape(word)}", text):
        return prefix
    return inside if word in text else 0.0


def score(words: list, f: dict, mode: str):
    """(score, [fields matched]) or None when some word isn't found at all."""
    total, where = 0.0, set()
    for w in words:
        s = _word_score(w, f["name"], 10, 7, 4)
        hit = {"name"} if s else set()
        if mode == "desc":
            for field, weights in (("id", (3, 2, 1)), ("generic", (4, 3, 2)), ("keywords", (4, 3, 2)),
                                   ("comment", (3, 2, 1.5)), ("categories", (1.5, 1, 0.5)), ("details", (2, 1.5, 1))):
                fs = _word_score(w, f[field], *weights)
                if fs:
                    hit.add(field)
                    s += fs
        if s == 0:
            return None
        total += s
        where |= hit
    return total, sorted(where)


def search(query: str, mode: str, apps, services, store, limit: int = 60) -> list:
    """Ranked matches: [{id, kind, name, comment, score, where}]."""
    words = tokens(query)
    if not words:
        return []
    mode = "desc" if mode == "desc" else "name"
    details = _details_texts(store) if mode == "desc" else {}
    out = []
    for kind, items in (("app", apps), ("service", services)):
        for item in items:
            r = score(words, _fields(item, kind, details), mode)
            if r:
                out.append({"id": item["id"], "kind": kind, "name": item.get("name") or item["id"],
                            "comment": item.get("comment") or "", "score": round(r[0], 2), "where": r[1]})
    out.sort(key=lambda m: (-m["score"], m["kind"] != "app", m["name"].lower()))
    return out[:max(1, min(int(limit), 200))]

STOPWORDS = frozenset("""a an the and or but if then so of to in on at by for with from into about over under between as is are was were be been being
am do does did doing have has had having i me my mine we our you your it its this that these those there here what which who whom whose
how why when where can could should would will shall may might must just also any some anything something someone more most very much many
need needs want wants like looking look find search show tell give get got use using used make made help please thanks thank installed install
app apps application applications program programs software tool tools thing things able ability open run running start""".split())


def keywords(text: str, limit: int = 8) -> list:
    """The content words of a sentence, in order, without filler ("do I have something that edits PDFs" -> edits, pdfs)."""
    seen, out = set(), []
    for w in tokens_unbounded(text):
        if w in STOPWORDS or len(w) < 2 or w in seen:
            continue
        seen.add(w)
        out.append(w)
    return out[:limit]


def tokens_unbounded(text: str) -> list:
    return re.findall(r"[a-z0-9][a-z0-9+._-]*", (text or "").lower())


def variants(word: str) -> list:
    """The word and a few simple stems, so "edits" also finds "edit" and "players" finds "player"."""
    out = [word]
    for suffix, keep in (("ing", 5), ("es", 4), ("ed", 4), ("s", 4)):
        if word.endswith(suffix) and len(word) >= keep + len(suffix) - 1:
            out.append(word[: -len(suffix)])
    return list(dict.fromkeys(out))


def search_any(words: list, apps, services, store, limit: int = 12) -> list:
    """Items matching ANY of the words (best-matching first). For retrieval, where a sentence has filler in it."""
    if not words:
        return []
    details = _details_texts(store)
    out = []
    for kind, items in (("app", apps), ("service", services)):
        for item in items:
            f = _fields(item, kind, details)
            total, matched, where = 0.0, 0, set()
            for w in words:
                best = None
                for v in variants(w):
                    r = score([v], f, "desc")
                    if r and (best is None or r[0] > best[0]):
                        best = r
                if best:
                    matched += 1
                    total += best[0]
                    where |= set(best[1])
            if matched:
                out.append({"id": item["id"], "kind": kind, "name": item.get("name") or item["id"],
                            "comment": item.get("comment") or "", "score": round(total + matched * 6, 2), "where": sorted(where),
                            "matched": matched})
    out.sort(key=lambda m: (-m["matched"], -m["score"], m["kind"] != "app", m["name"].lower()))
    return out[:max(1, min(int(limit), 50))]
