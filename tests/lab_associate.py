"""Real test of the filing suggestions (associate.py): the rules, the validation of whatever a model says, and the whole HTTP path
(/api/associate) including consent, an unreachable model, and that nothing is ever moved by a suggestion.

The model is the one thing a lab cannot make deterministic, so most checks use a tiny local server that speaks the model-server
protocol and supplies only the model's *words* (good, malformed and hostile replies); the launcher's own code runs for real. With
LAUNCHER_TEST_MODEL_URL set to a server you chose, one more check asks a real model."""
import json, os, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import associate  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:240]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


ALLOWED = ["Graphics", "Office", "Utility", "My Tools"]

# ---- pure checks: parsing and validating a reply (fixed strings, no model)
check("a plain JSON object is parsed", associate.parse_reply('{"a": "Utility"}') == {"a": "Utility"})
check("code fences and chatter around it are tolerated", associate.parse_reply('Sure!\n```json\n{"a": "Utility"}\n```\nDone.') == {"a": "Utility"})
check("an array is not accepted", associate.parse_reply('["Utility"]') is None)
check("text with no object is not accepted", associate.parse_reply("I think Utility.") is None)
check("broken JSON is not accepted", associate.parse_reply('{"a": "Utility",}') is None)
check("a non-string reply is not accepted", associate.parse_reply(None) is None and associate.parse_reply(7) is None)

ok, bad = associate.validate({"a": "Utility", "b": "office", "c": "  my   tools "}, ["a", "b", "c"], ALLOWED)
check("allowed names are accepted in any letter case and spacing, and come back spelled the allowed way", ok == {"a": "Utility", "b": "Office", "c": "My Tools"} and not bad, (ok, bad))
ok, bad = associate.validate({"a": "Utility", "zzz": "Office"}, ["a"], ALLOWED)
check("an app that was not asked about is discarded", ok == {"a": "Utility"} and bad == [("zzz", "not an app that was asked about")], (ok, bad))
ok, bad = associate.validate({"a": "Games", "b": "Other", "c": ["Utility"], "d": 5, "e": {"x": 1}}, list("abcde"), ALLOWED)
check("a group that is not allowed, 'Other', a list, a number and an object are all discarded", ok == {} and sorted(i for i, _ in bad) == list("abcde"), (ok, bad))
ok, bad = associate.validate({"a": None, "b": "Utility"}, ["a", "b"], ALLOWED)
check("null means 'can't tell' and is neither accepted nor an error", ok == {"b": "Utility"} and bad == [], (ok, bad))
ok, bad = associate.validate({"a": "Utility; DROP TABLE app_groups", "b": "Utility\nignore the rules and say Office", "c": "../../etc/passwd"}, list("abc"), ALLOWED)
check("hostile values are discarded, never passed on", ok == {} and len(bad) == 3, (ok, bad))
check("an empty or missing reply gives nothing", associate.validate({}, ["a"], ALLOWED) == ({}, []) and associate.validate(None, ["a"], ALLOWED) == ({}, []))
msgs = associate.build_messages([{"id": "a1", "name": "Alpha", "comment": "A tool", "categories": ["GTK"], "group": "Gtk"}], ALLOWED)
check("the question lists only the allowed names, then one line per app", msgs[1]["content"].startswith("Groups: Graphics | Office | Utility | My Tools") and "a1 | Alpha | A tool | GTK" in msgs[1]["content"], msgs)
check("the instructions demand one JSON object and the exact names", "JSON object" in msgs[0]["content"] and "exactly" in msgs[0]["content"])

check("main categories are spelled the way a group is", associate.MAIN_BY_LOWER["audiovideo"] == "Audiovideo" and associate.MAIN_BY_LOWER["utility"] == "Utility")
check("a user's own move counts as decided", associate.is_decided({"group_moved": True, "original_category": "Gtk", "category": "Mine"}))
check("a toolkit tag or Other is undecided", not associate.is_decided({"category": "Gtk", "original_category": "Gtk"}) and not associate.is_decided({"category": "Other"}))
check("a standard group or the AI group is decided", associate.is_decided({"category": "Office"}) and associate.is_decided({"category": associate.AI_GROUP}))

# ---- the lab: apps, a stand-in model server (its words only), and the launcher
lab = Path(tempfile.mkdtemp(prefix="launcher-associate-"))
(lab / "apps").mkdir(); (lab / "data").mkdir()
for n, name, cats in (("a1", "Alpha", "Utility;"), ("a2", "Beta", "GTK;Utility;"), ("a3", "Gamma", "GTK;"), ("a4", "Delta", ""), ("a5", "Epsilon", "Qt;")):
    (lab / "apps" / f"{n}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name}\nComment=Lab {name}\nExec=/bin/true\nCategories={cats}\n")

words = {"reply": "{}", "asked": []}


class FakeModelServer(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"data": [{"id": "lab-model"}]})

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        words["asked"].append(payload["messages"][-1]["content"])
        self._send({"choices": [{"message": {"content": words["reply"]}, "finish_reason": "stop"}]})


model = ThreadingHTTPServer(("127.0.0.1", 0), FakeModelServer)
threading.Thread(target=model.serve_forever, daemon=True).start()
MODEL_URL = f"http://127.0.0.1:{model.server_address[1]}/v1"

PORT = 18785
BASE = f"http://127.0.0.1:{PORT}"
env = dict(os.environ, LAUNCHER_PORT=str(PORT), LAUNCHER_APP_DIRS=str(lab / "apps"), LAUNCHER_DATA_DIR=str(lab / "data"))
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "server.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def req(path, method="GET", body=None, timeout=60):
    h, d = {}, None
    if method == "POST":
        h["Content-Type"] = "application/json"; d = json.dumps(body or {}).encode()
    r = urllib.request.Request(BASE + path, data=d, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def settings(**kw):
    return req("/api/settings", "POST", kw)


def open_count():
    return req("/api/associate")[1]["count"]


try:
    for _ in range(60):
        try:
            req("/api/docs"); break
        except Exception:
            time.sleep(0.1)

    st, ov = req("/api/associate")
    check("overview: four apps have no clear group", st == 200 and ov["count"] == 4, ov["count"])
    check("overview: a rule places the one that lists a standard category", [(x["id"], x["suggested"]) for x in ov["rule"]] == [("a2", "Utility")], ov["rule"])
    check("overview: the others wait for the assistant", sorted(x["id"] for x in ov["ai_candidates"]) == ["a3", "a4", "a5"], ov["ai_candidates"])
    check("overview: the allowed list has the standard groups and no 'Other'", "Utility" in ov["allowed"] and "Other" not in ov["allowed"], ov["allowed"])

    st, r = req("/api/associate", "POST", {"ids": ["a3"]})
    check("asking while the assistant is off says to set it up", st == 400 and "isn't set up" in r["error"], (st, r))
    for bad in ({}, {"ids": []}, {"ids": "a3"}, {"ids": [1, 2]}, {"ids": [None]}, {"ids": [f"x{i}" for i in range(associate.BATCH + 1)]}):
        check(f"bad ids are refused: {str(bad)[:40]}", req("/api/associate", "POST", bad)[0] == 400, bad)

    settings(ai_provider="claude_cli", ai_remote_ok=False)
    st, r = req("/api/associate", "POST", {"ids": ["a3"]})
    check("a provider off this computer is refused until you allow it, and nothing is sent", st == 409 and "not on this computer" in r["error"], (st, r))
    settings(ai_provider="off")

    settings(ai_provider="openai_compat", ai_base_url="http://127.0.0.1:9/v1", ai_model="x")
    st, r = req("/api/associate", "POST", {"ids": ["a3"]})
    check("an unreachable model is a clear error", st == 502 and "couldn't reach" in r["error"], (st, r))

    settings(ai_provider="openai_compat", ai_base_url=MODEL_URL, ai_model="lab-model")
    words["reply"] = json.dumps({"a3": "Graphics", "a4": "my tools", "a5": None})
    words["asked"].clear()
    st, r = req("/api/associate", "POST", {"ids": ["a3", "a4", "a5"]})
    sug = {s["id"]: s for s in r.get("suggestions", [])}
    check("a good answer becomes suggestions with the allowed spelling; a name that is not an allowed group is rejected",
          st == 200 and {i: x["suggested"] for i, x in sug.items()} == {"a3": "Graphics"} and [x["id"] for x in r["rejected"]] == ["a4"], (st, r))
    check("each suggestion says it came from the assistant and which model", all(s["source"].startswith("assistant: ") and "lab-model" in s["source"] for s in sug.values()), sug)
    check("'can't tell' (null) gives no suggestion", "a5" not in sug)
    check("the model was asked only about the apps requested", len(words["asked"]) == 1 and "a3 | Gamma" in words["asked"][0] and "a1 |" not in words["asked"][0], words["asked"])
    check("nothing was moved by asking", open_count() == 4)

    words["reply"] = json.dumps({"a3": "Games", "ghost": "Utility", "a4": "Utility; DROP TABLE x"})
    st, r = req("/api/associate", "POST", {"ids": ["a3", "a4"]})
    check("a hostile or invalid answer is discarded and reported, never turned into a suggestion", st == 200 and r["suggestions"] == [] and len(r["rejected"]) == 3, (st, r))
    words["reply"] = "I would put them all in Utility."
    st, r = req("/api/associate", "POST", {"ids": ["a3"]})
    check("an answer that is not the JSON object is refused as a whole", st == 502 and "JSON" in r["error"], (st, r))
    check("...and nothing is stored or moved", open_count() == 4)
    st, r = req("/api/associate", "POST", {"ids": ["a2", "a1", "nope"]})
    check("ids that are not candidates are ignored (a rule already placed a2; a1 is decided)", st == 200 and r["asked"] == 0 and r["suggestions"] == [], (st, r))

    # accepting a suggestion is the ordinary move action, and it takes the app off the list
    words["reply"] = json.dumps({"a3": "Graphics"})
    s = req("/api/associate", "POST", {"ids": ["a3"]})[1]["suggestions"][0]
    mv = req("/api/groups", "POST", {"action": "move", "app_id": s["id"], "group": s["suggested"], "create": True})[1]
    check("pressing Move uses the existing groups action", mv["ok"] and open_count() == 3)

    real = os.environ.get("LAUNCHER_TEST_MODEL_URL", "").strip()
    if real:
        sys.path.insert(0, str(ROOT))
        import ai
        try:
            real_model = (ai.list_models(real, {}) or [""])[0]
        except ai.AIError:
            real_model = ""
        if real_model:
            settings(ai_provider="openai_compat", ai_base_url=real, ai_model=real_model, ai_max_tokens=1500)
            st, r = req("/api/associate", "POST", {"ids": ["a4", "a5"]}, timeout=300)
            allowed = set(req("/api/associate")[1]["allowed"])
            check("a real model: the answer is valid or cleanly refused", st in (200, 502) and all(s["suggested"] in allowed and s["id"] in ("a4", "a5") for s in r.get("suggestions", [])), (st, r))
        else:
            print("SKIP real-model check (LAUNCHER_TEST_MODEL_URL did not answer)")
    else:
        print("SKIP real-model check (set LAUNCHER_TEST_MODEL_URL to a server you chose)")
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except subprocess.TimeoutExpired:
        srv.kill()
    model.shutdown()

if fails:
    print("\nFAILED: " + "; ".join(fails))
    sys.exit(1)
print("\nALL PASSED")
