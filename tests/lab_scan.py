"""Real test of scan.scan_apps: a desktop file in a later (higher priority) directory replaces the same-named one in an earlier directory
(the XDG desktop-file-id rule, e.g. ~/.local/share/applications over /usr/share/applications). Throwaway .desktop files only."""
import sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scan  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:220]}]" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def desktop(path: Path, name: str):
    path.write_text(f"[Desktop Entry]\nType=Application\nName={name}\nExec=/bin/true\n")


lab = Path(tempfile.mkdtemp(prefix="launcher-scan-"))
system, extra, user = lab / "system", lab / "extra", lab / "user"
for d in (system, extra, user):
    d.mkdir()
desktop(system / "tool.desktop", "Tool (system)")
desktop(system / "only-system.desktop", "Only System")
desktop(extra / "tool.desktop", "Tool (extra)")
desktop(user / "tool.desktop", "Tool (user)")
desktop(user / "only-user.desktop", "Only User")

names = sorted(a["name"] for a in scan.scan_apps([system, extra, user]))
check("the last directory wins for a same-named desktop file", "Tool (user)" in names and "Tool (system)" not in names and "Tool (extra)" not in names, names)
check("files that are not overridden still appear", "Only System" in names and "Only User" in names, names)
check("each application appears once", len(names) == 3, names)

solo = sorted(a["name"] for a in scan.scan_apps([system]))
check("a single directory is read as before", solo == ["Only System", "Tool (system)"], solo)
check("a missing directory is skipped", len(scan.scan_apps([lab / "nope", user])) == 2)

# ---- the "AI & Machine Learning" group is decided by concept words and the standard categories, never by product names
def group_of(name, comment="", cats="Utility;", exec_="/bin/true"):
    f = lab / f"g-{abs(hash((name, comment, cats)))}.desktop"
    f.write_text(f"[Desktop Entry]\nType=Application\nName={name}\nComment={comment}\nExec={exec_}\nCategories={cats}\n")
    return scan.parse_desktop(f)["category"]


AI = "AI & Machine Learning"
check("an app that says it is an LLM tool is in the AI group", group_of("Chat Box", "Run a local LLM") == AI)
check("the standard ArtificialIntelligence category puts an app in the AI group", group_of("Thing", "does stuff", "Science;ArtificialIntelligence;") == AI)
check("the standard MachineLearning category puts an app in the AI group", group_of("Thing2", "does stuff", "Development;MachineLearning;") == AI)
check("a generic phrase works", group_of("Studio", "Generative image tool") == AI)
check("short words need to be whole words: Mail and Paint are not AI", group_of("Mail", "Read email", "Network;") == "Network" and group_of("Paint", "Draw pictures", "Graphics;") == "Graphics")
check("a name alone (no concept word) does not put an app in the AI group", all(group_of(n, "", "Utility;") == "Utility" for n in ("Zorblax Runner", "Quillmaster", "Frobnicator Desk")))
check("...but the word AI as its own word still does", group_of("Local AI Studio", "", "Utility;") == AI)
CONCEPT_WORDS = {"ai", "llm", "llms", "embedding", "embeddings", "inference", "neural", "chatbot", "generative", "machine learning", "language model", "language models"}
check("the group keywords are only concept words (no product, model or personal names)", set(scan.AI_KEYS) <= CONCEPT_WORDS, scan.AI_KEYS)

if fails:
    print("\nFAILED: " + "; ".join(fails))
    sys.exit(1)
print("\nALL PASSED")
