"""Real test of the assistant (ai.py): evidence building, a real local model (opt-in: set LAUNCHER_TEST_MODEL_URL to a llama.cpp-style server you chose), one call
through the Claude CLI (subscription), consent rules, failures, persistence. Short prompts only."""
import json, os, shutil, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import ai, search  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:260]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def skip(name, why):
    print(f"SKIP {name} ({why})")


# The real-model checks are opt-in: LAUNCHER_TEST_MODEL_URL=http://127.0.0.1:<port>/v1 names a server you chose. Nothing is auto-picked,
# because the usual fallback (a server that loads a very large model when asked) must never be started by a test.
LOCAL = os.environ.get("LAUNCHER_TEST_MODEL_URL", "").strip()
MODEL = ""
if LOCAL:
    try:
        MODEL = (ai.list_models(LOCAL, {}) or [""])[0]
    except ai.AIError:
        MODEL = ""
local_up = bool(MODEL)

lab = Path(tempfile.mkdtemp(prefix="launcher-ai-"))
(lab / "apps").mkdir(); (lab / "data").mkdir()
for n, name, c, cat in (("labpdf", "Lab PDF Tool", "Edit, merge and sign PDF documents", "Office"),
                        ("labvid", "Lab Video Cutter", "Cut and join video clips", "AudioVideo"),
                        ("labcalc", "Lab Calculator", "Do arithmetic", "Utility")):
    (lab / "apps" / f"{n}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name}\nComment={c}\nExec=/bin/true\nCategories={cat};\n")
PORT = 18782
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_EXTRA_MODEL_PORTS=(LOCAL.rsplit(":", 1)[-1].split("/")[0] if LOCAL else ""), LAUNCHER_APP_DIRS=str(lab / "apps"), LAUNCHER_DATA_DIR=str(lab / "data"))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def req(path, method="GET", body=None, timeout=300):
    h, d = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def settings(**kw):
    return req("/api/settings", "POST", kw)


try:
    for _ in range(60):
        try:
            req("/api/icons"); break
        except Exception:
            time.sleep(0.1)

    # ---- evidence and keywords (no model involved)
    check("keywords drop the filler", search.keywords("Do I have anything that can edit PDF files?") == ["edit", "pdf", "files"], search.keywords("Do I have anything that can edit PDF files?"))
    apps = [{"id": "labpdf", "name": "Lab PDF Tool", "comment": "Edit, merge and sign PDF documents", "categories": ["Office"], "category": "Office"},
            {"id": "labvid", "name": "Lab Video Cutter", "comment": "Cut and join video clips", "categories": [], "category": "Video"}]
    import db
    store = db.get(tempfile.mkdtemp(prefix="launcher-ai-db-"))
    g = ai.gather("something that edits PDFs", apps, [], store, [{"name": "Office", "count": 1}, {"name": "Video", "count": 1}], ["Lab Video Cutter"], False)
    txt = ai.evidence_text(g)
    check("evidence names the installed match and the overview", "Lab PDF Tool" in txt and "2 apps" in txt and "Lab Video Cutter" in txt.split("Running now:")[1][:60], txt[:300])
    check("evidence does not include other sites when sources are off", "AVAILABLE" not in txt and g["candidates"] == [])
    check("the system prompt forbids inventing addresses and claiming actions", "Never invent web addresses" in ai.SYSTEM and "Never say you ran" in ai.SYSTEM)
    check("thinking blocks are removed from answers", ai._strip_thinking("<think>hmm</think>The answer.") == "The answer.")

    # ---- settings + consent
    check("a bad provider is refused", settings(ai_provider="skynet")[0] == 400)
    check("an API key pasted where a variable NAME belongs is refused", settings(ai_key_env="sk-ant-123")[0] == 400)
    check("chat before setup says how to fix it", (lambda r: r[0] == 400 and "set up" in r[1]["error"])(req("/api/ai/chat", "POST", {"message": "hi"})))
    check("a hosted server is refused until you agree data may leave the computer",
          settings(ai_provider="openai_compat", ai_base_url="https://api.example.invalid/v1", ai_model="x")[0] == 200
          and (lambda r: r[0] == 409 and "not on this computer" in r[1]["error"])(req("/api/ai/chat", "POST", {"message": "hi"})))
    check("status says it needs your OK", req("/api/ai/config")[1]["status"]["needs_ack"] is True)
    # a host NAME that only starts with "127." is a remote host, not this computer (consent must still be asked)
    for sneaky in ("http://127.evil.example.com/v1", "http://127.0.0.1.evil.example/v1", "http://localhost.evil.example/v1"):
        settings(ai_provider="openai_compat", ai_base_url=sneaky, ai_model="x", ai_remote_ok=False)
        s = req("/api/ai/config")[1]["status"]
        check(f"{sneaky} is not treated as this computer", s["local"] is False and s["needs_ack"] is True, s)
        check(f"...and chat to it is refused until you agree", req("/api/ai/chat", "POST", {"message": "hi"})[0] == 409)
    for real in ("http://127.0.0.1:9/v1", "http://127.1.2.3:9/v1", "http://localhost:9/v1", "http://[::1]:9/v1"):
        check(f"{real} is this computer", ai.is_local(real) is True)

    # ---- a server that is not there
    settings(ai_provider="openai_compat", ai_base_url="http://127.0.0.1:9/v1", ai_model="x")
    st, r = req("/api/ai/chat", "POST", {"message": "hello there"}, timeout=60)
    check("an unreachable server gives a clear error, not a crash", st == 502 and "couldn't reach" in r["error"], (st, r))
    check("...and nothing half-saved: no conversation was created", req("/api/ai/chats")[1]["chats"] == [])

    # ---- the real local model
    if local_up:
        st, d = req("/api/ai/detect", "POST")
        check("detect finds the running llama.cpp server and its model", any(s["base_url"] == LOCAL and MODEL in s["models"] for s in d.get("servers", [])), d)
        settings(ai_provider="openai_compat", ai_base_url=LOCAL, ai_model=MODEL, ai_remote_ok=False)
        check("a local server needs no consent", req("/api/ai/config")[1]["status"]["ready"] is True and req("/api/ai/config")[1]["status"]["local"] is True)
        st, m = req(f"/api/ai/models?base_url={LOCAL}")
        check("models are listed from the server", st == 200 and MODEL in m["models"], m)
        st, tt = req("/api/ai/test", "POST")
        check("the test button works against the real model", st == 200 and tt["ok"] and tt["reply"], tt)
        t0 = time.time()
        st, c = req("/api/ai/chat", "POST", {"message": "Do I have anything that can edit PDF files?"})
        if st != 200 or "pdf" not in c.get("reply", "").lower():
            st, c = req("/api/ai/chat", "POST", {"message": "Do I have an app to edit PDF documents?"})      # one retry: models vary
        check(f"real answer from the local model ({time.time()-t0:.0f}s)", st == 200 and len(c["reply"]) > 10, c)
        check("the answer is about the installed PDF app", "pdf" in c["reply"].lower(), c["reply"][:200])
        check("answers carry the evidence as clickable items", any(m["id"] == "labpdf" for m in c["refs"]["installed"]), c["refs"])
        check("answers end with new-tab search links (no embedded sites)", len(c["refs"]["elsewhere"]) >= 5 and all(l["url"].startswith("https://") for l in c["refs"]["elsewhere"]))
        check("reasoning text never leaks into the answer", "<think>" not in c["reply"] and c["reply"].strip() == c["reply"])
        cid = c["chat_id"]
        st, c2 = req("/api/ai/chat", "POST", {"chat_id": cid, "message": "And one for cutting video?"})
        check("a follow-up in the same conversation works", st == 200 and c2["chat_id"] == cid and c2["reply"], c2)
        msgs = req(f"/api/ai/chat?id={cid}")[1]["messages"]
        check("the whole conversation is stored in order", [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"], [m["role"] for m in msgs])
        check("each answer remembers which model and how long", msgs[1]["meta"].get("label") and msgs[1]["meta"].get("seconds") is not None)
        check("the conversation is listed", any(ch["id"] == cid for ch in req("/api/ai/chats")[1]["chats"]))
        check("unknown conversation is a 404", req("/api/ai/chat", "POST", {"chat_id": 999999, "message": "hi"})[0] == 404)
        check("an empty message is refused", req("/api/ai/chat", "POST", {"message": "   "})[0] == 400)
        out = {}
        def ask(i):
            out[i] = req("/api/ai/chat", "POST", {"message": f"Do I have a calculator? ({i})"})[0]
        ts = [threading.Thread(target=ask, args=(i,)) for i in range(2)]
        [t.start() for t in ts]; [t.join() for t in ts]
        check("two questions at once: one answers, the other is told to wait (one model, one question at a time)", set(out.values()) <= {200, 429} and 200 in out.values(), out)
        req("/api/ai/chat-delete", "POST", {"id": cid})
        check("a conversation can be deleted", all(ch["id"] != cid for ch in req("/api/ai/chats")[1]["chats"]) and req(f"/api/ai/chat?id={cid}")[1]["messages"] == [])
        settings(ai_key_env="LAB_MISSING_KEY_VAR")
        st, r = req("/api/ai/chat", "POST", {"message": "hello"})
        check("a named API-key variable that isn't set is reported", st == 400 and "LAB_MISSING_KEY_VAR" in r["error"], r)
        settings(ai_key_env="")
    else:
        skip("real local model checks", "set LAUNCHER_TEST_MODEL_URL to a server you chose to run them")

    # ---- the subscription (Claude CLI): consent first, then one real call
    if shutil.which("claude"):
        settings(ai_provider="claude_cli", ai_remote_ok=False)
        st, r = req("/api/ai/chat", "POST", {"message": "hi"})
        check("the Claude subscription is refused until you agree data may leave the computer", st == 409, (st, r))
        settings(ai_remote_ok=True)
        st, c = req("/api/ai/chat", "POST", {"message": "Do I have anything that can edit PDF files?"}, timeout=200)
        check("real answer through the Claude subscription", st == 200 and len(c["reply"]) > 10 and "pdf" in c["reply"].lower(), (st, str(c)[:300]))
    else:
        skip("claude cli checks", "claude command not installed")
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
