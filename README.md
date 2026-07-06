# Desktop Assistant

A Python assistant for Windows 10/11 that completes computer tasks on your behalf:
it types, clicks, scrolls, runs PowerShell, manages files, and drives a real browser
to fulfil natural-language requests — then **verifies** what it did and reports back.
Every mutation is dry-run first, gated on your explicit approval, journaled, and
reversible with one Undo click.

Perception and planning run on **Google Gemini** (vision + function calling); the
model name is a single constant in `assistant/config.py` (`MODEL_NAME`, overridable
via `ASSISTANT_MODEL`).

To survive free-tier rate limits, the LLM layer is a **fallback chain**: providers
are tried in order (`ASSISTANT_PROVIDERS`, default `gemini,groq,custom`), and when
one exhausts its quota mid-task the next takes over seamlessly — every provider is
stateless and replays the full conversation history. `groq` needs only
`GROQ_API_KEY` (free at console.groq.com); `custom` is any OpenAI-compatible
endpoint (OpenRouter, Cerebras, GitHub Models, local Ollama) via
`OPENAI_COMPAT_BASE_URL` / `_API_KEY` / `_MODEL`. Providers without keys are
skipped. Screenshots are sent only to vision-capable models (auto-detected from
the model name, overridable with `GROQ_VISION` / `OPENAI_COMPAT_VISION`); text-only
models get a placeholder note instead.

> **Note — what changed from the previous version of this repo:** the repo previously
> contained a Tauri 2 + React + Rust screen-overlay assistant (`src/`, `src-tauri/`).
> That code is left in place untouched, but it is superseded by this Python assistant,
> which is a ground-up rebuild with a different architecture: a FastAPI web UI instead
> of an overlay, a code-first agent loop instead of pure GUI actions, and server-side
> safety rails (scope checks, dry-run approval gate, undo journal) that the old version
> did not have. The Rust agent's Gemini retry policy and function-calling tool design
> informed `assistant/llm.py`. One deliberate deviation from the original dependency
> list: the `google-generativeai` SDK is end-of-life, so `assistant/llm.py` uses its
> supported successor `google-genai`.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m playwright install chromium

copy .env.example .env   # then put your real GEMINI_API_KEY in .env
```

Get a Gemini API key at https://aistudio.google.com/apikey. The app fails with a
clear message if the key is missing.

## Run

```powershell
.\.venv\Scripts\python main.py        # UI at http://127.0.0.1:8300
```

Open the URL, type a task into the chat box, and watch the agent's steps stream
live in the right-hand log. A status pill next to the title tells you what's
happening at a glance: **Thinking...** (pulsing blue, with a live "running
X..." bubble in the chat) while it's actively working, **Waiting for your
answer/approval** (pulsing amber) when it's blocked on you, and **Done**
(green) or **Error** (red) once the run ends. When the agent needs input it
asks inline; when it wants to mutate files it shows a before→after plan with
**Approve / Cancel** buttons and blocks until you decide. The **Undo last
run** button rolls back everything the most recent run changed.

## Tests

```powershell
.\.venv\Scripts\python -m pytest tests/ -v
```

The acceptance suite mocks only the LLM planning step; the agent loop, scope
checks, approval gate, journal, undo, and HTTP endpoints all run for real
against a temp folder.

## Architecture

```
assistant/
  config.py     env keys, MODEL_NAME, allowed/denied roots, MAX_STEPS
  agent.py      observe -> plan -> act -> verify loop; approval + journal wiring
  llm.py        Gemini client (vision + function calling) behind a mockable interface
  safety.py     scope checks, shell screening, blocking ApprovalGate / AnswerBox
  journal.py    per-run undo journal (JSONL) + undo_last_run()
  task_memory.py  learned playbooks: cache + replay a clean run's tool-call sequence
  tools/
    shell.py    run_shell via PowerShell (primary path for anything scriptable)
    files.py    journaled list/read/rename/move/copy/soft-delete
    search.py   filename lookup via the Windows Search index (no custom index to maintain)
    media.py    OS media keys (play/pause/skip/volume) + now-playing lookup
    screen.py   mss screenshots (vision input)
    gui.py      pywinauto/UI Automation first, pyautogui fallback (controls OTHER apps)
    windows.py  window list/focus/resize
    web.py      Playwright browser control
webui/
  app.py        FastAPI: SSE streaming, approval/answer/undo endpoints
  static/       single-page chat UI (plain HTML/CSS/JS)
logs/<run_id>/  actions.log + journal.jsonl + trash/ per task
tests/          end-to-end acceptance suite
main.py         entry point (uvicorn)
```

### How the agent decides

Per step it picks the most reliable path, in order: **script it** (PowerShell/
Python via `run_shell` or the file tools) → **drive the browser** (Playwright,
never blind clicks) → **GUI automation** (UI Automation by control name/role;
raw coordinates only as a last resort).

When it needs to *locate* something by name rather than act on a known path,
it calls `find_files` first — a query against the Windows Search index (the
same one File Explorer's search box uses) instead of guessing paths or
recursively walking directories. There's no separate index for the app to
build or keep in sync; it's only ever as stale as what Windows itself has
already indexed.

For media playback (skip/previous/play-pause/volume), it calls `media_control`
directly instead of finding and focusing a player window: media keys are
handled by Windows' System Media Transport Controls (SMTC), which routes them
to whichever app currently holds the active media session regardless of
focus. `now_playing` reads that same session (app/title/artist/status) so the
agent verifies the actual title changed instead of asking you to check.

## Learned playbooks (faster on repeat)

When a run finishes cleanly — reaches `done` with no error, refusal, or
cancelled plan anywhere along the way — the agent saves the exact tool-call
sequence that got it there, keyed on the task text. A close-enough repeat of
that request (matched by word overlap, e.g. "skip the song" against "Can you
skip the current song on Spotify?") replays the saved steps directly,
**skipping the LLM planning turns entirely** — the earlier example above went
from a multi-second, multi-turn plan to a ~130ms replay. Matching is
deliberately literal (no embeddings, no network calls): it catches
paraphrases and shortenings of the same request but not synonyms or a big
reword, and a miss just falls back to normal planning, same as before this
existed.

This does not weaken any safety rail: a replayed mutation still dry-runs,
still shows you the plan, and still blocks on Approve/Cancel exactly like a
freshly planned one. If anything in the replay doesn't go cleanly (the world
changed since it was recorded), it abandons the replay and re-plans through
the LLM instead of pushing a stale plan through.

Playbooks persist in `task_memory.json` at the repo root across runs and
process restarts. `GET /api/memory` lists what's cached; `POST
/api/memory/clear` wipes it.

## Recurring routines (scheduled keyboard/mouse takeover)

Ask for anything repeated — *"click the OK button in the Backup window every 30
seconds for 5 minutes"*, *"press F15 every 2 minutes until I say stop"*, *"take
a screenshot every hour, 8 times"*. Instead of looping (and burning API quota
per click), the agent composes a **routine**: a schedule (`every_seconds` + a
bound: `count`, `duration_seconds`, or `until_stopped`) over steps drawn from
its normal tool vocabulary — so anything it can do once, it can do on a
schedule. The plan is shown for approval like any mutation; ticks then run
locally in a background thread with **zero LLM calls**, deadline-anchored so
step latency doesn't drift the schedule.

Control and containment:
- routines appear in the UI's **Routines panel** with live tick counts and a
  **Stop** button (`POST /api/routines/{id}/stop` works too);
- **panic switch**: slam the mouse into the top-left screen corner —
  pyautogui's failsafe trips and the routine aborts;
- steps are whitelisted to interaction/read tools — file mutations stay behind
  their own per-batch approval gate and cannot ride inside a routine;
- one active routine at a time (the keyboard/mouse is exclusive), a minimum
  tick interval (`ROUTINE_MIN_INTERVAL`), and auto-abort after 3 consecutive
  failing ticks.

## Safety model

The rails live in the agent and tool wrappers — the web UI only *surfaces*
them. Bypassing the UI cannot bypass the gates.

- **Scope.** Operations are allowed inside the current user's profile (computed
  at runtime) and non-system data drives. `C:\Windows`, `C:\Program Files`,
  `C:\Program Files (x86)`, and `C:\ProgramData` are refused by default,
  including paths that merely *resolve* there, as are free-form shell commands
  screened for system paths, registry edits, shutdowns, formats, etc. Refusal
  isn't final, though: the agent asks you first — an "Allow this outside the
  normal scope?" prompt through the same Approve/Cancel gate as file mutations
  — and only proceeds if you say yes. Nothing out-of-scope ever happens
  silently; you decide per action.
- **Dry-run + approval gate.** Every batch mutation goes through
  `apply_file_operations`: the full before→after plan is validated, shown to
  you, and the agent **blocks** until you Approve or Cancel.
- **Undo journal.** Every mutating action is journaled (original names recorded
  before any rename) in `logs/<run_id>/journal.jsonl`. `POST /api/undo` (the
  Undo button) reverses the last run. Deletes are soft — items move to the
  run's `trash/` folder, never permanently removed.
- **Hard stops.** Permanent deletion, overwriting existing files, sending
  messages/email, submitting forms, purchases, and credentials are never done
  autonomously. Typing/filling anything credential-shaped is refused outright.
- **Runaway protection.** `MAX_STEPS` per task plus detection of the same tool
  call repeating with identical arguments.

## Worked walkthrough

Task: *“Go through my files in `C:\Users\you\Desktop\projects` and rename all
the folders using an x-y-z convention.”*

1. The convention is ambiguous, so the agent asks inline: *“What exact naming
   convention should I use?”* You reply: *“lowercase kebab-case”*.
2. It lists the directory, then proposes a dry-run plan:
   `Holiday Photos → holiday-photos`, `Tax Documents 2024 → tax-documents-2024`, …
   The approval panel renders the diff; nothing has touched the disk yet.
3. You click **Approve**. The renames execute through the journaled file tool.
4. The agent re-lists the directory, confirms the new names match the plan, and
   reports: *“Renamed 3 folders and verified by re-listing.”*
5. Changed your mind? Click **Undo last run** — the journal replays in reverse
   and the original names come back.

This exact flow is what `tests/test_acceptance.py` automates.
