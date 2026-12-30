"""Groups (the categories apps are filed under): create, rename, delete, and move an app between them.

Each app has an ORIGINAL category from its desktop entry. What the page shows is the effective group:

    effective = the group you moved the app to           (table app_groups)
             or the new name of its renamed category     (table group_aliases)
             or its original category

Groups you create are kept even while empty (table groups). Nothing here changes a .desktop file.

Rules, so no operation ever loses an app:
  * rename  : every app in the group follows the new name (a built-in category is remembered as an alias,
              so apps that appear later under it follow too).
  * delete  : apps you had moved INTO the group go back to their own category; apps that belong to it by
              origin are filed under "Other". "Other" itself can't be deleted.
  * move    : to an existing group, or (create=True) a new one. Moving an app back to where it already
              belongs just clears the override ("automatic").
Names are 1-40 characters, unique ignoring case, and can't be one of the page's own entries.
"""

import re
import time

DEFAULT_GROUP = "Other"
RESERVED = {"all", "services", "top used", "missing"}
MAX_NAME = 40


class GroupError(ValueError):
    """A refused operation; the message is meant for the user."""


def clean_name(name) -> str:
    if not isinstance(name, str):
        raise GroupError("a group name is required")
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME:
        raise GroupError(f"a group name must be 1 to {MAX_NAME} characters")
    if re.search(r"[\x00-\x1f\x7f]", name) or name.startswith("@"):
        raise GroupError("that name can't be used")
    if name.lower() in RESERVED:
        raise GroupError(f'"{name}" is one of the page\'s own entries; pick another name')
    return name


def read_state(store) -> dict:
    return {
        "custom": [n for (n,) in store.query("SELECT name FROM groups ORDER BY position, name")],
        "overrides": dict(store.query("SELECT app_id, group_name FROM app_groups")),
        "aliases": dict(store.query("SELECT original, name FROM group_aliases")),
    }


def effective(app: dict, state: dict) -> str:
    original = app.get("category") or DEFAULT_GROUP
    return state["overrides"].get(app["id"]) or state["aliases"].get(original, original)


def apply(apps, state: dict) -> list:
    """Copies of the apps with `category` = their effective group (and `original_category` kept)."""
    out = []
    for a in apps:
        eff = effective(a, state)
        out.append({**a, "category": eff, "original_category": a.get("category") or DEFAULT_GROUP,
                    "group_moved": a["id"] in state["overrides"]})
    return out


def names(apps_original, state: dict) -> dict:
    """effective group name -> app count (custom groups included with 0)."""
    counts = {}
    for a in apps_original:
        e = effective(a, state)
        counts[e] = counts.get(e, 0) + 1
    for n in state["custom"]:
        counts.setdefault(n, 0)
    return counts


def listing(apps_original, state: dict) -> list:
    renamed_from = {}
    for orig, new in state["aliases"].items():
        renamed_from.setdefault(new, []).append(orig)
    out = []
    for name, count in sorted(names(apps_original, state).items(), key=lambda kv: kv[0].lower()):
        out.append({"name": name, "count": count, "custom": name in state["custom"],
                    "renamed_from": renamed_from.get(name, []), "protected": name == DEFAULT_GROUP})
    return out


def _find(existing: dict, name: str):
    """The canonical spelling of an existing group (case-insensitive), or None."""
    low = name.lower()
    return next((n for n in existing if n.lower() == low), None)


# --------------------------------------------------------------------------- operations

def create(store, apps_original, name) -> dict:
    name = clean_name(name)
    state = read_state(store)
    if _find(names(apps_original, state), name):
        raise GroupError(f'there is already a group called "{name}"')
    with store.tx() as con:
        pos = con.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM groups").fetchone()[0]
        con.execute("INSERT INTO groups (name, position, created) VALUES (?, ?, ?)", (name, pos, time.time()))
    return {"name": name}


def rename(store, apps_original, old, new) -> dict:
    new = clean_name(new)
    state = read_state(store)
    existing = names(apps_original, state)
    old = _find(existing, old) if isinstance(old, str) else None
    if not old:
        raise GroupError("that group doesn't exist")
    clash = _find(existing, new)
    if clash and clash != old:
        raise GroupError(f'there is already a group called "{new}"')
    originals = {a.get("category") or DEFAULT_GROUP for a in apps_original}
    with store.tx() as con:
        for orig in originals | set(state["aliases"]):
            if state["aliases"].get(orig, orig) == old:               # a built-in category that is (now) called `old`
                if new == orig:
                    con.execute("DELETE FROM group_aliases WHERE original = ?", (orig,))
                else:
                    con.execute("INSERT INTO group_aliases (original, name) VALUES (?, ?) "
                                "ON CONFLICT(original) DO UPDATE SET name = excluded.name", (orig, new))
        con.execute("UPDATE app_groups SET group_name = ? WHERE group_name = ?", (new, old))
        if old in state["custom"]:
            con.execute("UPDATE groups SET name = ? WHERE name = ?", (new, old))
    return {"name": new}


def delete(store, apps_original, name) -> dict:
    state = read_state(store)
    existing = names(apps_original, state)
    name = _find(existing, name) if isinstance(name, str) else None
    if not name:
        raise GroupError("that group doesn't exist")
    if name == DEFAULT_GROUP:
        raise GroupError(f'"{DEFAULT_GROUP}" is where apps land when a group is deleted, so it stays')
    originals = {a.get("category") or DEFAULT_GROUP for a in apps_original}
    with store.tx() as con:
        for orig in originals | set(state["aliases"]):
            if state["aliases"].get(orig, orig) == name:              # apps that belong here by origin
                con.execute("INSERT INTO group_aliases (original, name) VALUES (?, ?) "
                            "ON CONFLICT(original) DO UPDATE SET name = excluded.name", (orig, DEFAULT_GROUP))
        moved_in = con.execute("DELETE FROM app_groups WHERE group_name = ?", (name,)).rowcount   # they go back where they came from
        con.execute("DELETE FROM groups WHERE name = ?", (name,))
    return {"name": name, "moved_back": moved_in}


def move(store, apps_original, app_id, group, create_missing: bool = False) -> dict:
    app = next((a for a in apps_original if a["id"] == app_id), None)
    if not app:
        raise GroupError("unknown app")
    state = read_state(store)
    if group in (None, ""):                                            # "automatic": back to its own category
        with store.tx() as con:
            con.execute("DELETE FROM app_groups WHERE app_id = ?", (app_id,))
        return {"group": effective(app, {**state, "overrides": {}})}
    existing = names(apps_original, state)
    target = _find(existing, group) if isinstance(group, str) else None
    if not target:
        if not create_missing:
            raise GroupError("that group doesn't exist")
        target = clean_name(group)
        with store.tx() as con:
            pos = con.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM groups").fetchone()[0]
            con.execute("INSERT INTO groups (name, position, created) VALUES (?, ?, ?)", (target, pos, time.time()))
        state = read_state(store)
    natural = effective(app, {**state, "overrides": {}})
    with store.tx() as con:
        if target == natural:
            con.execute("DELETE FROM app_groups WHERE app_id = ?", (app_id,))
        else:
            con.execute("INSERT INTO app_groups (app_id, group_name) VALUES (?, ?) "
                        "ON CONFLICT(app_id) DO UPDATE SET group_name = excluded.group_name", (app_id, target))
    return {"group": target}
