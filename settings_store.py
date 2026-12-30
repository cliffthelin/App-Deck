"""Validation of the launcher's settings (settings.json).

`validate_settings` is pure: it takes the POSTed body and returns only the keys that
were present (so saving one setting never touches the others) or raises ValueError.
"""

SETTING_DEFAULTS = {
    "status_poll_seconds": 5,       # how often the page asks /api/status
    "log_watch_seconds": 60,        # how long to watch the logs after an app is powered on (0 = off)
    "log_files": [],                # extra text logs to watch besides the built-in list
    "update_scan": "manual",        # manual | daily | weekly
    "ai_provider": "off",           # off | openai_compat (Ollama, llama.cpp, LM Studio, any OpenAI-style server) | claude_cli
    "ai_base_url": "",              # e.g. http://127.0.0.1:11434/v1
    "ai_model": "",                 # the model name on the OpenAI-style server (for example the name your server lists)
    "ai_claude_model": "",          # optional: which Claude model the subscription should use (blank = Claude Code's default)
    "ai_key_env": "",               # NAME of an environment variable holding an API key (the key itself is never stored)
    "ai_remote_ok": False,          # you agreed that questions + your app list may leave this computer
    "ai_search_sources": False,     # let the assistant also read this computer's apt/snap/flatpak package lists (off by default)
    "ai_max_tokens": 1500,
    "body": {"flow": "rows", "fit": True, "single": False},   # how the categories are arranged in the body (see _clean_body)
    "layout": {"header": "top", "sidebar": "left"},   # which edge of the window each bar is docked to
    "ui_state": {},                 # where you left off: selected filters, search text, scroll (saved by the page as you go)
}

UPDATE_SCAN_CHOICES = ("manual", "daily", "weekly")
AI_PROVIDERS = ("off", "openai_compat", "claude_cli")
MAX_LOG_FILES = 20


def _int_in_range(body, key, lo, hi):
    value = body[key]
    import math
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and not math.isfinite(value)) \
            or int(value) != value:
        raise ValueError(f"{key} must be a whole number")
    value = int(value)
    if not lo <= value <= hi:
        raise ValueError(f"{key} must be between {lo} and {hi}")
    return value


def _clean_process_match(spec_in):
    if not isinstance(spec_in, dict):
        raise ValueError("process_match must be an object")
    clean = {}
    for aid, s in spec_in.items():
        if not isinstance(aid, str) or not aid:
            continue
        if s is None:
            clean[aid] = None           # null = forget my override for this app (use the automatic default)
            continue
        if not isinstance(s, dict):
            continue
        clean[aid] = {"names": _name_list(s.get("names")), "cmdline_contains": _name_list(s.get("cmdline_contains")),
                      "untracked": bool(s.get("untracked"))}
    return clean


BODY_FLOWS = ("rows", "columns")


def _clean_body(value):
    """How the body shows categories. flow rows: categories stacked, apps side by side; columns: categories side by side, apps
    stacked. fit: size things to the screen so the one direction needs no scrolling. single: one category at a time."""
    if not isinstance(value, dict):
        raise ValueError("body must be an object")
    unknown = set(value) - {"flow", "fit", "single"}
    if unknown:
        raise ValueError("body has unknown part(s): " + ", ".join(sorted(map(str, unknown))))
    out = dict(SETTING_DEFAULTS["body"])
    if "flow" in value:
        if value["flow"] not in BODY_FLOWS:
            raise ValueError("body.flow must be one of " + ", ".join(BODY_FLOWS))
        out["flow"] = value["flow"]
    for flag in ("fit", "single"):
        if flag in value:
            if not isinstance(value[flag], bool):
                raise ValueError(f"body.{flag} must be true or false")
            out[flag] = value[flag]
    return out


DOCK_POSITIONS = ("top", "bottom", "left", "right")
DOCK_SECTIONS = ("header", "sidebar")


def _clean_layout(value):
    """Where the header bar and the filter sidebar are docked (like a desktop taskbar): top, bottom, left or right."""
    if not isinstance(value, dict):
        raise ValueError("layout must be an object")
    unknown = set(value) - set(DOCK_SECTIONS)
    if unknown:
        raise ValueError("layout has unknown part(s): " + ", ".join(sorted(map(str, unknown))))
    out = dict(SETTING_DEFAULTS["layout"])
    for part, pos in value.items():
        if pos not in DOCK_POSITIONS:
            raise ValueError(f"layout.{part} must be one of " + ", ".join(DOCK_POSITIONS))
        out[part] = pos
    return out


def _clean_ui_state(value):
    """What the page remembers between visits. Only these keys, with small limits."""
    if not isinstance(value, dict):
        raise ValueError("ui_state must be an object")
    out = {}
    f = value.get("filters")
    if f is not None:
        if not isinstance(f, list) or len(f) > 30 or not all(isinstance(x, str) and 0 < len(x) <= 100 for x in f):
            raise ValueError("ui_state.filters must be a short list of names")
        out["filters"] = f
    q = value.get("query")
    if q is not None:
        if not isinstance(q, str) or len(q) > 200:
            raise ValueError("ui_state.query must be text of at most 200 characters")
        out["query"] = q
    if value.get("search_mode") is not None:
        if value["search_mode"] not in ("name", "desc"):
            raise ValueError("ui_state.search_mode must be name or desc")
        out["search_mode"] = value["search_mode"]
    sc = value.get("scroll")
    if sc is not None:
        if isinstance(sc, bool) or not isinstance(sc, (int, float)) or not 0 <= sc <= 1_000_000:
            raise ValueError("ui_state.scroll must be a number")
        out["scroll"] = int(sc)
    return out


def _name_list(value):
    """A list of names; a comma-separated string (what a text box gives) is split, never iterated per character."""
    if isinstance(value, str):
        value = value.split(",")
    return [str(n).strip() for n in (value or []) if str(n).strip()][:20]


def _clean_log_files(value):
    if not isinstance(value, list) or len(value) > MAX_LOG_FILES:
        raise ValueError(f"log_files must be a list of at most {MAX_LOG_FILES} paths")
    out = []
    for p in value:
        if not isinstance(p, str) or not p.strip() or len(p) > 300 or "\0" in p:
            raise ValueError("log_files entries must be non-empty path strings")
        if not (p.startswith("/") or p.startswith("~/")):
            raise ValueError("log_files entries must be absolute paths (or start with ~/)")
        out.append(p.strip())
    return out


def _ai_base_url(value):
    """http(s) URL of a model server; no embedded credentials, and never the link-local/metadata range."""
    from urllib.parse import urlparse
    if value == "":
        return ""
    if not isinstance(value, str) or len(value) > 300:
        raise ValueError("ai_base_url must be a URL")
    u = urlparse(value.strip())
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise ValueError("ai_base_url must be an http:// or https:// address with no user name or password in it")
    if u.hostname.startswith("169.254.") or u.hostname.lower() in ("metadata.google.internal",):
        raise ValueError("that address is not allowed")
    return value.strip().rstrip("/")


def validate_settings(body: dict) -> dict:
    clean = {}
    import re
    if "ai_provider" in body:
        if body["ai_provider"] not in AI_PROVIDERS:
            raise ValueError("ai_provider must be one of " + ", ".join(AI_PROVIDERS))
        clean["ai_provider"] = body["ai_provider"]
    if "ai_base_url" in body:
        clean["ai_base_url"] = _ai_base_url(body["ai_base_url"])
    if "ai_model" in body:
        m = body["ai_model"]
        if not isinstance(m, str) or len(m) > 120 or re.search(r"[\x00-\x1f]", m):
            raise ValueError("ai_model must be a short model name")
        clean["ai_model"] = m.strip()
    if "ai_claude_model" in body:
        m = body["ai_claude_model"]
        if m != "" and not (isinstance(m, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,80}", m)):
            raise ValueError("ai_claude_model must be a model name such as sonnet, opus, or a full model id")
        clean["ai_claude_model"] = m
    if "ai_key_env" in body:
        k = body["ai_key_env"]
        if k != "" and not (isinstance(k, str) and re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", k)):
            raise ValueError("ai_key_env must be the NAME of an environment variable (capital letters, digits, underscores), not the key itself")
        clean["ai_key_env"] = k
    for flag in ("ai_remote_ok", "ai_search_sources"):
        if flag in body:
            if not isinstance(body[flag], bool):
                raise ValueError(f"{flag} must be true or false")
            clean[flag] = body[flag]
    if "ai_max_tokens" in body:
        clean["ai_max_tokens"] = _int_in_range(body, "ai_max_tokens", 200, 4000)
    if "process_match" in body:
        clean["process_match"] = _clean_process_match(body["process_match"])
    if "layout" in body:
        clean["layout"] = _clean_layout(body["layout"])
    if "body" in body:
        clean["body"] = _clean_body(body["body"])
    if "ui_state" in body:
        clean["ui_state"] = _clean_ui_state(body["ui_state"])
    if "status_poll_seconds" in body:
        clean["status_poll_seconds"] = _int_in_range(body, "status_poll_seconds", 2, 300)
    if "log_watch_seconds" in body:
        clean["log_watch_seconds"] = _int_in_range(body, "log_watch_seconds", 0, 3600)
    if "log_files" in body:
        clean["log_files"] = _clean_log_files(body["log_files"])
    if "update_scan" in body:
        if body["update_scan"] not in UPDATE_SCAN_CHOICES:
            raise ValueError(f"update_scan must be one of {', '.join(UPDATE_SCAN_CHOICES)}")
        clean["update_scan"] = body["update_scan"]
    unknown = set(body) - set(clean) - {"process_match"}
    if unknown:
        raise ValueError("unknown setting(s): " + ", ".join(sorted(unknown)))
    return clean


def with_defaults(stored: dict) -> dict:
    """Stored settings with defaults filled in (what the page should display)."""
    merged = dict(SETTING_DEFAULTS)
    merged.update(stored or {})
    return merged
