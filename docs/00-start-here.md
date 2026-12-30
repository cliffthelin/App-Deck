# Start here

> What AppDeck is, how these guides fit together, and the four rules every part of it follows.

## What it is

A small web page, served only on your own computer, that lists the apps and services installed on a Linux desktop,
**organizes** them into groups, gives **quality details** about each one, and lets you **search** them. It is not a store and it
does not host other websites: anything outside this computer (a store page, a code host, a web search, an AI website) is a link
that opens in a **new browser tab** with your search already filled in.

It is written in the Python standard library plus plain HTML and JavaScript. There is nothing to install.

## The guides, in the order to read them

| Guide | Read it to learn |
|-------|------------------|
| [Detect the machine](doc:01-detect-the-machine) | what to look for on any computer, the exact read-only probes, and how to read the result |
| [Recreate it step by step](doc:02-recreate-step-by-step) | the build order for a new machine, with the test that proves each step |
| [Deterministic first, assistant second](doc:03-deterministic-vs-ai) | which decisions are plain code, which go to an AI, and how every AI answer is checked |
| [Data and privacy](doc:04-data-and-privacy) | what is stored, what leaves the computer, and how to share the code without sharing yourself |
| [Testing](doc:05-testing) | how the real-lab tests work and how to add one |

You can run the detection from the **Help** page: press **Check this computer**.

## The four rules

1. **Organize, don't host.** The launcher lists, groups, describes and searches what is on this computer. Everything else is a
   new-tab link. Nothing from the outside is rendered inside the page.
2. **Deterministic first.** Every decision that a rule can make is made by a small stored function that gives the same answer for
   the same inputs. Only what no rule can decide is ever handed to an AI, and the AI's answer is checked by code before it is used.
3. **The launcher suggests; you act.** An assistant may read evidence and propose. It never launches, installs, moves or changes
   anything. Moving an app to a group, applying an update or stopping a program are explicit buttons you press.
4. **Nothing leaves the computer without your say-so.** A model on this computer needs no permission. A model somewhere else
   (including a subscription service) is used only after you allow it in Settings, and a key is never stored: Settings holds only
   the **name** of an environment variable.

## Words used in these guides

| Word | Meaning |
|------|---------|
| desktop entry | a `.desktop` file: the standard text file that describes one app (name, command, categories, icon) |
| group | what the sidebar calls a category. It starts as the app's own first category and you can rename, create, delete and move |
| undetermined | the answer a deterministic function returns when it cannot decide. It is a result, not an error |
| provenance | where an answer came from: `rule: ...` or `assistant: <model label>` |
| lab | a throwaway server with its own data folder and made-up desktop entries, used by every test |

## Where the code lives

| Area | Files |
|------|-------|
| Reading the machine | `scan.py` (apps, services), `drives.py`, `procs.py`, `icons.py`, `detect.py` |
| Remembering | `db.py`, `migrate.py`, `settings_store.py`, `usage.py`, `logwatch.py` |
| Deciding | `groups.py`, `search.py`, `discover.py`, `associate.py`, `details.py`, `updates.py` |
| The assistant | `ai.py` |
| The page | `index.html`, `static/ext-*.js`, `static/*.css`, `docs/` + `helpdocs.py` |
| The server | `server.py` (loopback only, one JSON route per feature) |
