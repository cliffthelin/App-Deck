"""The assistant: chat about the apps and services you have, and what else you could get.

How it works (so you can trust what it says):
  1. RETRIEVAL is ordinary code, not the model. From your question the launcher finds what is installed
     (search.py) and, only if you turn it on, what this computer's package lists (apt, snap, flatpak) offer.
     Anything beyond that is a hand-off: the answer ends with links that open new tabs on Snap Store, Flathub,
     GitHub and so on, with the search filled in. The launcher never embeds other sites.
  2. The model only READS that evidence and answers in plain language. It is told to separate "installed" from
     "available to install", to give the exact install command from the evidence, and never to claim it ran anything.
  3. It cannot do anything: it has no tools, and the launcher never installs for it.

Providers:
  openai_compat  any server that speaks the OpenAI chat API: your local llama.cpp / Ollama / LM Studio, or a hosted one
                 (an API key, if the server needs one, is read from an environment variable whose NAME you set)
  claude_cli     the Claude Code command-line tool in print mode, using your Claude subscription (no API key),
                 started with every tool turned off, no saved session, and none of your hooks or settings

Privacy: a local server (127.0.0.1) keeps everything on this computer. Anything else (a hosted server, or the Claude
subscription) receives your question and a short list of apps from this computer, so it only runs after you agree
in Settings (ai_remote_ok).
"""

import concurrent.futures
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

import discover
import search

CHAT_TIMEOUT = 240
TEST_TIMEOUT = 45
MAX_MESSAGE_CHARS = 2000
HISTORY_TURNS = 8
MAX_CONTEXT_CHARS = 7000
CANDIDATES_PER_SOURCE = 4
SOURCE_WAIT_SECONDS = 14
# Order matters: the Settings form uses the first server found. llama.cpp-style servers come first; Ollama is last because
# answering through it can load a very large model into memory. A server on another port can be added without editing code:
# LAUNCHER_EXTRA_MODEL_PORTS=11500,9000 (loopback ports, comma separated; they are probed first).
_DEFAULT_PORTS = (("llama.cpp server", 8080), ("llama.cpp server", 8081), ("LM Studio", 1234),
                  ("vLLM / other", 8001), ("text-generation-webui", 5000), ("Ollama", 11434))


def _probe_ports() -> tuple:
    extra = []
    for part in os.environ.get("LAUNCHER_EXTRA_MODEL_PORTS", "").split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= 65535 and all(int(part) != p for _, p in _DEFAULT_PORTS + tuple(extra)):
            extra.append((f"model server (port {part})", int(part)))
    return tuple(extra) + _DEFAULT_PORTS


PROBE_PORTS = _probe_ports()

_busy = threading.Semaphore(1)                 # one question at a time: a local model is one GPU


class AIError(Exception):
    """Something went wrong that the user can act on (message is for them). `status` is the HTTP code to use."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- configuration

def is_local(url: str) -> bool:
    """True only for this computer's loopback: `localhost`, or a real loopback IP address (127.x.x.x, ::1).
    A NAME that merely starts with "127." (127.evil.example, 127.0.0.1.evil.example) is a remote host."""
    host = (urlparse(url or "").hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def status(settings: dict) -> dict:
    """What the page needs to know: is the assistant set up, is it local, does it need your OK first."""
    provider = settings.get("ai_provider", "off")
    if provider == "off":
        return {"provider": "off", "ready": False, "local": True, "needs_ack": False, "label": "Not set up", "problem": "not set up"}
    if provider == "claude_cli":
        found = shutil.which("claude")
        return {"provider": provider, "ready": bool(found) and bool(settings.get("ai_remote_ok")), "local": False,
                "needs_ack": not settings.get("ai_remote_ok"),
                "label": "Claude subscription" + (f" ({settings['ai_claude_model']})" if settings.get("ai_claude_model") else ""),
                "problem": "" if found else "the claude command was not found on this computer"}
    url = settings.get("ai_base_url") or ""
    local = is_local(url)
    problem = "" if url and settings.get("ai_model") else "choose a server address and a model"
    label = f"{settings.get('ai_model') or 'no model'} at {urlparse(url).netloc or '?'}"
    return {"provider": provider, "ready": not problem and (local or bool(settings.get("ai_remote_ok"))), "local": local,
            "needs_ack": (not local) and not settings.get("ai_remote_ok"), "label": label, "problem": problem}


# --------------------------------------------------------------------------- talking to model servers

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A model server never needs to redirect; following one would resend the API key to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http_json(url, payload=None, headers=None, timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json", "User-Agent": "AppDeck", **(headers or {})})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = exc.read(400).decode("utf-8", "replace")
        raise AIError(f"the model server answered HTTP {exc.code}: {body[:200]}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AIError(f"couldn't reach the model server ({getattr(exc, 'reason', exc)})")
    except ValueError:
        raise AIError("the model server did not answer with JSON (is that really an OpenAI-style server?)")


def _auth(settings) -> dict:
    env = settings.get("ai_key_env") or ""
    key = os.environ.get(env, "") if env else ""
    if env and not key:
        raise AIError(f"the environment variable {env} is not set for the launcher, so there is no API key to send", 400)
    return {"Authorization": f"Bearer {key}"} if key else {}


def models_of(payload) -> list:
    """Model names from an OpenAI-style /models answer (also llama.cpp's and Ollama's variants)."""
    names = []
    for key in ("data", "models"):
        for m in (payload.get(key) or []) if isinstance(payload, dict) else []:
            if isinstance(m, dict):
                n = m.get("id") or m.get("name") or m.get("model")
                if isinstance(n, str) and n:
                    names.append(n)
    return list(dict.fromkeys(names))


def list_models(base_url: str, settings: dict, send_key: bool = True) -> list:
    """Model names at base_url. The API key is only sent when send_key is true (the server the user configured)."""
    headers = _auth(settings) if send_key else {}
    return models_of(_http_json(base_url.rstrip("/") + "/models", headers=headers, timeout=8))


def detect_local() -> list:
    """Model servers answering on this computer's usual ports (loopback only)."""
    def probe(item):
        label, port = item
        base = f"http://127.0.0.1:{port}/v1"
        try:
            models = models_of(_http_json(base + "/models", timeout=2.5))
        except AIError:
            return None
        return {"label": label, "base_url": base, "models": models} if models else None
    with concurrent.futures.ThreadPoolExecutor(len(PROBE_PORTS)) as pool:
        return [r for r in pool.map(probe, PROBE_PORTS) if r]


def _strip_thinking(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I).strip()


def _complete_openai(settings, messages, timeout) -> str:
    base = (settings.get("ai_base_url") or "").rstrip("/")
    payload = {"model": settings.get("ai_model"), "messages": messages, "temperature": 0.3, "stream": False,
               "max_tokens": int(settings.get("ai_max_tokens") or 1500)}
    reply = _http_json(base + "/chat/completions", payload, _auth(settings), timeout)
    try:
        choice = reply["choices"][0]
        text = _strip_thinking(choice["message"].get("content") or "")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise AIError("the model server's answer had an unexpected shape")
    if not text:
        if choice.get("finish_reason") == "length":
            raise AIError("the model used all of its allowed length thinking and never answered; raise 'Longest answer' in Settings")
        raise AIError("the model returned an empty answer")
    return text


def _complete_claude(settings, messages, timeout) -> str:
    exe = shutil.which("claude")
    if not exe:
        raise AIError("the claude command was not found on this computer", 400)
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    transcript = "\n\n".join(f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}" for m in messages if m["role"] != "system")
    argv = [exe, "-p", "--output-format", "text", "--tools", "", "--no-session-persistence", "--setting-sources", "",
            "--strict-mcp-config", "--disable-slash-commands", "--system-prompt", system]
    if settings.get("ai_claude_model"):
        argv += ["--model", settings["ai_claude_model"]]
    try:
        with tempfile.TemporaryDirectory(prefix="launcher-ai-") as cwd:           # a folder with nothing in it
            proc = subprocess.run(argv, input=transcript + "\n\nAssistant:", capture_output=True, text=True, timeout=timeout, cwd=cwd)
    except subprocess.TimeoutExpired:
        raise AIError("Claude took too long to answer")
    except OSError as exc:
        raise AIError(f"couldn't start the claude command: {exc}")
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        why = ((proc.stderr or out or "no output").strip().splitlines() or ["no output"])[0][:200]
        raise AIError(f"Claude didn't answer: {why}")
    return out


def complete(settings: dict, messages: list, timeout: int = CHAT_TIMEOUT) -> str:
    st = status(settings)
    if st["provider"] == "off":
        raise AIError("the assistant isn't set up yet: choose a model in Settings", 400)
    if st["problem"]:
        raise AIError(st["problem"], 400)
    if st["needs_ack"]:
        raise AIError("this model is not on this computer: confirm in Settings that your questions and a short list of your apps may be sent to it", 409)
    if not _busy.acquire(blocking=False):
        raise AIError("the assistant is still answering the last question; wait a moment", 429)
    try:
        return (_complete_claude if st["provider"] == "claude_cli" else _complete_openai)(settings, messages, timeout)
    finally:
        _busy.release()


def test(settings: dict) -> dict:
    """A tiny round trip so Settings can say 'works' or why not."""
    t0 = time.time()
    text = complete(settings, [{"role": "system", "content": "Reply with the single word: ready"},
                               {"role": "user", "content": "Are you there?"}], timeout=TEST_TIMEOUT)
    return {"ok": True, "reply": text[:120], "seconds": round(time.time() - t0, 1)}


# --------------------------------------------------------------------------- the evidence

def _overview(apps, services, groups_listing, running_names) -> str:
    top = ", ".join(f"{g['name']} ({g['count']})" for g in sorted(groups_listing, key=lambda g: -g["count"])[:14] if g["count"])
    run = ", ".join(running_names[:15]) or "nothing noticed"
    return f"This computer has {len(apps)} apps and {len(services)} system services. Groups: {top}. Running now: {run}."


def _short(text, n=170):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _candidates(words: list) -> list:
    """What this computer's package lists offer: apt, snap, flatpak, searched at the same time (slow ones are skipped, not waited for)."""
    if not words:
        return []
    queries = [" ".join(words[:2]), words[0]] if len(words) > 1 else [words[0]]
    out = []
    pool = concurrent.futures.ThreadPoolExecutor(4)
    futures = {}
    for source in ("apt", "snap", "flatpak"):
        futures[pool.submit(_first_hit, source, queries)] = source
    try:
        for fut in concurrent.futures.as_completed(futures, timeout=SOURCE_WAIT_SECONDS):
            try:
                out += fut.result()
            except Exception:
                continue
    except concurrent.futures.TimeoutError:
        pass
    pool.shutdown(wait=False)
    order = {"apt": 0, "snap": 1, "flatpak": 2}
    return sorted(out, key=lambda r: order[r["source"]])


def _first_hit(source, queries):
    for q in queries:
        r = discover.run(source, q)
        if r["results"]:
            return r["results"][:CANDIDATES_PER_SOURCE]
    return []


def gather(message: str, apps, services, store, groups_listing, running_names, use_sources: bool) -> dict:
    words = search.keywords(message)
    installed = search.search_any(words, apps, services, store, 10)
    candidates = _candidates(words) if use_sources else []
    return {"words": words, "installed": installed, "candidates": candidates,
            "overview": _overview(apps, services, groups_listing, running_names)}


SYSTEM = (
    "You are the assistant inside AppDeck, a page that lists the apps and services on the user's Ubuntu computer. "
    "Answer using the EVIDENCE below, plus general knowledge about what well-known software does. "
    "Keep two things clearly apart: INSTALLED (already on this computer) and AVAILABLE (not installed yet, can be installed). "
    "When you recommend something available, give the exact install command shown in the evidence. "
    "Never say you ran, opened or installed anything: you can't. Never invent web addresses: for anything not installed the page "
    "shows the user search links (Snap Store, Flathub, GitHub...) under your answer. If the evidence has nothing relevant, say so "
    "plainly and suggest better words to search for. Be brief: a short paragraph or a short list, no preamble."
)


def evidence_text(g: dict) -> str:
    lines = [g["overview"], "", "INSTALLED (matching the question):"]
    lines += [f"- {m['name']} [{m['kind']}]: {_short(m['comment'])}" for m in g["installed"]] or ["- nothing on this computer matched"]
    if g["candidates"]:
        lines += ["", "AVAILABLE (found in download sources, search results only):"]
        for c in g["candidates"]:
            tail = f" | already installed" if c.get("installed") else (f" | install: {c['install_cmd']}" if c.get("install_cmd") else f" | page: {c['url']}" if c.get("url") else "")
            lines.append(f"- {c['title']} ({c['source']}): {_short(c['summary'], 140)}{tail}")
    return "\n".join(lines)[:MAX_CONTEXT_CHARS]


def build_messages(history: list, message: str, g: dict) -> list:
    msgs = [{"role": "system", "content": SYSTEM + "\n\nEVIDENCE:\n" + evidence_text(g)}]
    for h in history[-HISTORY_TURNS:]:
        if h["role"] in ("user", "assistant"):
            msgs.append({"role": h["role"], "content": _short(h["content"], 1500)})
    msgs.append({"role": "user", "content": message})
    return msgs


def refs_of(g: dict) -> dict:
    """What to show under the answer: the same evidence the model saw, as clickable items."""
    return {"installed": [{"id": m["id"], "kind": m["kind"], "name": m["name"], "comment": _short(m["comment"], 120)} for m in g["installed"]],
            "available": [{k: c.get(k) for k in ("source", "title", "summary", "installed", "install_cmd", "url")} for c in g["candidates"]],
            "elsewhere": discover.handoff(" ".join(g["words"][:3]))}


def chat(settings, store, message, chat_id, apps, services, groups_listing, running_names) -> dict:
    """One question: gather evidence, ask the model, remember both sides. Raises AIError."""
    message = (message or "").strip()
    if not message:
        raise AIError("type a question first", 400)
    message = message[:MAX_MESSAGE_CHARS]
    st = status(settings)
    if not st["ready"]:
        complete(settings, [])                      # raises the right explanation (not set up / needs your OK / ...)
    if chat_id and not store.ai_chat_exists(chat_id):
        raise AIError("that conversation no longer exists", 404)
    history = store.ai_messages(chat_id) if chat_id else []
    g = gather(message, apps, services, store, groups_listing, running_names, bool(settings.get("ai_search_sources", True)))
    t0 = time.time()
    reply = complete(settings, build_messages(history, message, g))
    seconds = round(time.time() - t0, 1)
    if not chat_id:
        chat_id = store.ai_chat_create(message[:60])
    refs = refs_of(g)
    store.ai_message_add(chat_id, "user", message)
    store.ai_message_add(chat_id, "assistant", reply, {"refs": refs, "provider": st["provider"], "label": st["label"],
                                                      "seconds": seconds, "searched_sources": bool(g["candidates"])})
    return {"chat_id": chat_id, "reply": reply, "refs": refs, "label": st["label"], "seconds": seconds, "words": g["words"]}
