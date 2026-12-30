"""Filing apps that the grouping rules could not place: rules first, the assistant only for what is left, every answer checked.

The flow (docs/03-deterministic-vs-ai.md describes it for a rebuild on another machine):

  1. is_decided(app)   app is in a standard freedesktop group, the AI group, or you moved it yourself -> nothing to do.
  2. rule_group(app)   the app lists a standard main category among its own Categories (e.g. "GTK;Utility;") -> that group,
                       source "rule: categories". Deterministic and repeatable.
  3. what is left      goes to the assistant in batches, with a closed list of allowed group names. The reply must be one JSON
                       object; every key must be an app that was asked about and every value an allowed name (or null). Anything
                       else is thrown away, never stored. A failure is reported, never turned into a guess.
  4. nothing is applied here. These are suggestions; moving an app is the existing /api/groups "move" action, and you press it.
"""

import json
import re

import ai

# freedesktop "main categories" (the ones a menu is built from). Spelled the way scan.py spells a group: "AudioVideo" -> "Audiovideo".
MAIN_CATEGORIES = ("AudioVideo", "Audio", "Video", "Development", "Education", "Game", "Graphics", "Network", "Office",
                   "Science", "Settings", "System", "Utility")
MAIN_BY_LOWER = {c.lower(): c.title() for c in MAIN_CATEGORIES}
AI_GROUP = "AI & Machine Learning"
FALLBACK = "Other"
BATCH = 20                       # apps per question: a local model answers a short list reliably
MAX_COMMENT = 120


def base_group(app: dict) -> str:
    return app.get("original_category") or app.get("category") or FALLBACK


def is_decided(app: dict) -> bool:
    if app.get("group_moved"):
        return True
    g = base_group(app)
    return g == AI_GROUP or g.lower() in MAIN_BY_LOWER


def rule_group(app: dict):
    """The first standard main category the app itself lists, as a group name; None when it lists none."""
    for c in app.get("categories") or []:
        if c.lower() in MAIN_BY_LOWER:
            return MAIN_BY_LOWER[c.lower()]
    return None


def allowed_groups(existing_names) -> list:
    return sorted((set(existing_names) | set(MAIN_BY_LOWER.values()) | {AI_GROUP}) - {FALLBACK}, key=str.lower)


def brief(app: dict) -> dict:
    return {"id": app["id"], "name": app.get("name") or app["id"], "comment": (app.get("comment") or "")[:MAX_COMMENT],
            "categories": app.get("categories") or [], "group": base_group(app)}


def overview(apps, existing_group_names) -> dict:
    """The deterministic half: what needs judgment, what a rule can already answer, what only the assistant could."""
    open_apps = [a for a in apps if a.get("exists", True) and not is_decided(a)]
    rule, rest = [], []
    for a in open_apps:
        g = rule_group(a)
        if g:
            rule.append({**brief(a), "suggested": g, "source": "rule: the app's own categories"})
        else:
            rest.append(brief(a))
    return {"count": len(open_apps), "rule": rule, "ai_candidates": rest, "allowed": allowed_groups(existing_group_names)}


# --------------------------------------------------------------------------- the assistant step

SYSTEM = ("You file desktop apps into groups. Use ONLY the group names you are given, spelled exactly as written. "
          "Reply with one JSON object that maps each app id to a group name, or to null when the text does not tell you. "
          "No other text.")


def build_messages(batch, allowed) -> list:
    lines = [f"{a['id']} | {a['name']} | {a['comment']} | {';'.join(a['categories'])}" for a in batch]
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": "Groups: " + " | ".join(allowed) + "\n\nApps (id | name | description | categories):\n" + "\n".join(lines)}]


def parse_reply(text: str):
    """The JSON object inside a reply (code fences and chatter around it are tolerated), or None."""
    if not isinstance(text, str):
        return None
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def validate(reply, asked_ids, allowed) -> tuple:
    """(accepted {id: group}, rejected [(id, why)]). Only an asked id with an allowed group name (any letter case) is accepted."""
    canon = {a.lower(): a for a in allowed}
    asked = set(asked_ids)
    accepted, rejected = {}, []
    for key, value in (reply or {}).items():
        if not isinstance(key, str) or key not in asked:
            rejected.append((str(key)[:60], "not an app that was asked about"))
        elif value is None:
            continue                                       # "can't tell" is a fine answer
        elif not isinstance(value, str) or re.sub(r"\s+", " ", value).strip().lower() not in canon:
            rejected.append((key, "not one of the allowed groups"))
        else:
            accepted[key] = canon[re.sub(r"\s+", " ", value).strip().lower()]
    return accepted, rejected


def suggest(settings: dict, candidates, ids, allowed, complete=None) -> dict:
    """Ask the configured assistant about the requested candidate apps (at most BATCH). ai.AIError passes through unchanged."""
    complete = complete or ai.complete
    wanted = {i for i in ids if isinstance(i, str)}
    batch = [a for a in candidates if a["id"] in wanted][:BATCH]
    if not batch:
        return {"suggestions": [], "rejected": [], "asked": 0, "label": ai.status(settings)["label"]}
    text = complete(settings, build_messages(batch, allowed))
    reply = parse_reply(text)
    label = ai.status(settings)["label"]
    if reply is None:
        raise ai.AIError("the assistant did not answer with the JSON object that was asked for; nothing was changed", 502)
    accepted, rejected = validate(reply, [a["id"] for a in batch], allowed)
    by_id = {a["id"]: a for a in batch}
    return {"suggestions": [{**by_id[i], "suggested": g, "source": f"assistant: {label}"} for i, g in accepted.items()],
            "rejected": [{"id": i, "why": w} for i, w in rejected], "asked": len(batch), "label": label}
