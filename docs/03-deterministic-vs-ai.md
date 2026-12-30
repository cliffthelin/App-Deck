# Deterministic first, assistant second

> Which decisions are plain code, which are handed to an AI, and how every AI answer is checked before it is used.

## The principle

Do as much as possible with stored functions that give the same answer for the same input. Use an AI only for the part that no rule
can decide (matching vague descriptions to groups, judging whether two things are the same), and treat what it says as a **proposal**
that code validates and a person accepts.

## Task by task

| Task | The deterministic rule | "Undetermined" when | What the assistant may do | How its answer is checked |
|------|------------------------|---------------------|---------------------------|---------------------------|
| Put an app in a group | an AI-related word or the standard AI category, else the first category the entry lists | the group is a technical tag (a toolkit name) or `Other` | choose a group from a closed list | must be valid JSON; every key an asked app; every value an allowed group name or `null` |
| Suggest a group for such an app | the first **standard main category** anywhere in the entry's `Categories` | the entry lists no standard main category | the same closed-list choice | as above |
| Which processes are an app's | exact program name / file / interpreted script; generic names excluded | the app is marked untracked | nothing: you type a name in Settings | n/a |
| Find an app's icon | override, then `Icon=`, then a theme lookup | no file found | nothing | n/a |
| Where an app came from | `Exec` path, `flatpak run <id>`, `dpkg -S` | origin `manual` (a valid answer) | nothing | n/a |
| Is an app missing and why | file or command lookup, drive state | n/a | nothing | n/a |
| Search what is installed | word match on name, or name + description (with simple word stems) | no match | nothing | n/a |
| "Find me an app that does X" (chat) | retrieval by words from your question: installed apps, services, your groups, what is running | little or nothing matched | read that evidence and answer in words | the answer is shown beside the evidence it saw, as clickable items; it cannot act |
| Look outside the computer | build new-tab links with your words filled in | n/a | nothing | links are `https` only, opened with `rel="noopener noreferrer"` |

## The filing flow (implemented in `associate.py`)

```text
for every app:
    decided?          moved by you, in a standard group, or in the AI group    -> done, leave it
    rule_group(app)   first standard main category in its own Categories       -> suggestion, source "rule: ..."
    otherwise         candidate for the assistant
candidates, 20 at a time:
    ask the assistant  (closed list of group names; reply = one JSON object)
    validate           drop anything not asked about or not an allowed name
    show               suggestion, source "assistant: <model label>"
you press Move        the existing groups "move" action; nothing else changes anything
```

### The question

The system message says: file each app into **only** the listed groups, spelled exactly; reply with one JSON object mapping each app
id to a group name, or `null` when the text does not tell; no other text. The user message is the allowed group names, then one line
per app: `id | name | description (120 characters) | categories`.

### The checks

| Check | Effect of failing it |
|-------|----------------------|
| The reply contains a JSON object (code fences and chatter around it are tolerated) | the whole answer is refused with an error; nothing is changed or stored |
| A key is not an app that was asked about | that entry is discarded and listed as rejected |
| A value is not one of the allowed names (any letter case) | that entry is discarded and listed as rejected |
| A value is `null` | the app simply stays undecided |

Allowed names are your existing groups plus the standard main groups, never `Other`. A name that does not exist yet is created only when you press Move.

### Provenance

Every suggestion carries where it came from: `rule: the app's own categories` or `assistant: <the model label>`. A failure
(unreachable server, no consent, an unusable answer) is reported as a failure. It is never turned into a suggestion.

## Rules for adding another assistant step

1. Write the deterministic function first. It returns a result or "undetermined".
2. Send only the undetermined items, in small batches, with a **closed vocabulary** to choose from.
3. Ask for a strict shape (one JSON object) and validate it in code. Reject, never repair.
4. Record provenance with the answer so it can be explained and regenerated.
5. Never let it act. It proposes; a button you press performs the change through the same route a manual change uses.
6. Respect consent: a model on this computer needs none; anything else is refused until you allow it in Settings.
7. Test the validator with fixed strings (good, wrong shape, hostile), and test the real model only in an opt-in lab.

## Where the assistant gets its model

| Provider | Setting | Notes |
|----------|---------|-------|
| A server on this computer | address + model name (use **Detect** in Settings) | answers stay on the computer; no key |
| The Claude command | none; uses the logged-in subscription | sends your question and a short app list off the computer, so it is refused until you allow it once in Settings; started with tools off |
| Any OpenAI-style server | address, model, and the **name** of an environment variable that holds a key | the key itself is never stored |

A model that loads a very large model into memory when first asked can freeze a small machine: run short, watched tests only.
