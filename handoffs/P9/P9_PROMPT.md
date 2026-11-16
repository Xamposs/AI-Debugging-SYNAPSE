# P9 — first real use: freezes, console windows, navigation, simple LLM settings, seeing the code

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. An independent reviewer re-verifies everything, so report facts,
not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, `server/app.py`,
`server/hub.py`, `server/hub_events.py`, `server/tests.py`, `runner/`, `checks/runner.py`,
`app_launcher.py`, `store.py`, `web/` (all files), `README.md`.

**What happened.** The owner used SYNAPSE for the first time on Encomm-Kalhas (482 files, 11 000+
symbols, a test suite that takes more than 20 minutes):

1. He pressed **Run tests**; a **console window** opened; he switched windows; the app **froze
   completely**; **Quit SYNAPSE** did nothing for a long time.
2. In the project he saw "very little": nine package circles. He expected to see the whole project
   and its code.
3. The **LLM settings** are too complicated (Kind, Base URL, key environment variable, three role
   selects, all at once).
4. From **LLM settings** / **Setup** he found no way back to **Projects**.
5. A banner said "352 files in css, csv, diff, html, json, markdown, toml, vimdoc, yaml are not
   mapped: run synapse grammars fetch" although grammars had been fetched (those are data/markup
   files and are not mapped by design).
6. After a restart the hub once showed only the heading "Projects" with nothing under it.

**Causes the reviewer found in the code** (confirm and fix; look for more of the same kind):

- `server/app.py` `/ws` (and `server/hub_events.py`) run **synchronous SQLite work on the asyncio
  event loop** (`Store(...)`, `events_since(...)` inside `async def`, every poll). During a large
  test run the database is busy (thousands of results, tracing, triage); a blocked read blocks the
  **whole server**: every page, every API call and the Quit request. Any other `async def` that
  touches SQLite, files or subprocesses has the same defect.
- The hub runs under `pythonw.exe` (no console). Every child process started **without**
  `CREATE_NO_WINDOW` (test runs in `runner/run.py`, `runner/multirun.py`, checkers in
  `checks/runner.py`, git, toolchains, runtime commands) opens a **new visible console window**.

Do the sections in order; finish each (tests, green gates) before the next. Limitations you cannot
remove go in the report and you continue. Stop only for a true requirement conflict.

## Rules

- No git writes. Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`,
  `.gitignore`, `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report and screenshots). No new dependencies. Target read-only; events
  append-only; no `skip`, `xfail`, `noqa`, `type: ignore`; LF. List choices in the report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P8 part 1: culprit isolation; P9 and P8B inputs`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 The server never freezes; Quit always works

- **No blocking work on the event loop.** Every `async def` endpoint and WebSocket handler does
  SQLite, file and subprocess work only through `await asyncio.to_thread(...)` (or a dedicated
  executor). Prefer plain `def` endpoints (FastAPI runs them in the thread pool) unless the handler
  must be async. Add a test helper that fails if the event loop is blocked for more than 200 ms
  while a background thread holds a write transaction on the same database, and use it on `/ws`,
  the hub events stream and the main API endpoints.
- **Bounded database waits** for UI reads: read connections use a short busy timeout (≤ 2 s) and
  the UI gets "busy, retrying" instead of a hang; writers commit in batches (test results: one
  transaction per ≤ 200 results) so readers are never starved.
- **Separate thread pool** for UI requests vs. background work, so a full test run, checkers,
  isolation or diagnosis cannot exhaust the threads that serve pages.
- **Quit / stop**: `POST /api/shutdown` and `synapse stop` respond within 1 s, cancel every running
  job (tests, checkers, diagnosis, isolation, runtime commands), **kill their process trees**, and
  the process exits within 10 s even if a job does not cooperate (hard exit after the grace period).
  The page shows "Stopping…" immediately.
- A **watchdog** inside the hub logs (to `hub.log`) any event-loop stall longer than 1 s with the
  stack of the loop thread, so a future freeze can be diagnosed.
- Tests: the loop-block helper above; shutdown during a fake long test run (a fake tool that sleeps
  60 s) returns within 1 s and leaves no child process; UI endpoints answer within 500 ms while a
  fake run writes 5 000 results.

## §2 No console windows

- One helper, e.g. `encomm_synapse/proc.py` `popen(...)` / `run(...)`, that on Windows always adds
  `CREATE_NO_WINDOW` (and for long jobs `CREATE_NEW_PROCESS_GROUP` so the tree can be killed), with
  `stdin=DEVNULL`. **Every** subprocess call in the package goes through it (grep proves it; add a
  test that scans the source for `subprocess.Popen(` / `subprocess.run(` outside `proc.py` and
  fails). Exception: the app-window launch of the browser, which must stay visible.
- `synapse run` (the user's application) keeps its output in the runtime log and the page; no
  console.

## §3 Running tests on a large project

- **Run tests** opens a small menu: **Affected tests** (default when there are recent changes),
  **Failed tests**, **Full suite** (shows the known test count and the duration of the last full run,
  e.g. "3 214 tests · last full run 23 min"), **Map tests** (coverage), each with one line saying
  what it does. Rename the "auto" toggle to "Auto-run affected tests".
- While a run is going: a progress bar with tests done / total (from streaming results; for pytest
  use the tracing plugin's per-test events or JUnit incremental parsing; when the total is unknown,
  show the count and elapsed time), the current test name, elapsed time, and **Cancel** (kills the
  tree, records the run as cancelled, keeps the results so far).
- The header status changes from "last: manual · 0 passed" to plain words: "Running full suite —
  412 / 3 214 · 3 min", "Last run: 3 214 tests, 2 failed · 23 min ago", "No tests run yet".
- Tests for the menu actions, progress events, cancel.

## §4 Navigation

- One persistent top bar on every page: **Projects** (always visible, returns to the list),
  the current project name when inside one, **Setup**, **Models** (renamed from "LLM settings"),
  **Notifications**, and **Quit** at the far right, visually separated (it is destructive).
- Every dialog closes with ×, Esc, and a click outside; the page behind is never replaced by a
  dialog. Setup is a page section reachable from the bar; the project list is always visible on the
  hub below it when there are projects.
- The hub never renders an empty page: while loading it shows "Loading projects…"; on error a
  message with Retry; with zero projects the three-step setup.
- Browser back/forward work (hash routes `#/`, `#/setup`, `#/models`, `#/p/<id>`).

## §5 Models: simple by default

Replace the settings dialog with a **Models** page:

- **Add a model** as cards: OpenAI, Anthropic, Google Gemini, DeepSeek, OpenRouter, Groq, Mistral,
  xAI, and **Local (Ollama / LM Studio)**. Choosing a card asks only for what that provider needs:
  the **API key** (not for local), then loads the **model list** from the provider and shows it as
  a select (with a sensible default pre-selected per provider, and free text if the list fails),
  then **Test** (shows ok + latency or the error in one sentence) and **Save**. The name is derived
  ("OpenAI · gpt-…"). For Local, "Find local models" runs automatically and lists what is running.
- **Advanced** (collapsed): kind, base URL, key environment variable, extra headers, max tokens.
- **How diagnosis uses them**: one choice "Models per diagnosis: 1 · 2 · 2 + referee · 3" (the P6
  modes in plain words) and, under it, which saved model plays which part, **filled automatically**
  (first saved = A, second = B, third = referee; prefer different providers for A and B) and
  editable. A short line explains the mode chosen ("Two models check each other; a third decides if
  they disagree").
- Saved models listed with Test / Edit / Remove. Keys masked as today.

## §6 Seeing the whole project and its code

The aggregated map stays (it is what keeps a large project readable), but the owner must be able to
see and open **everything**:

- **Explorer** panel on the left (collapsible), like an IDE: the folder tree with every indexed file
  and, inside each file, its classes/functions/methods; counts per folder; badges on items with
  failures, problems, static errors, recent changes, untested changes; a filter box. Clicking a
  folder/file/symbol focuses it on the map at the right level (opening packages as needed).
- **Code viewer** panel (right side or bottom, resizable): clicking any file or symbol shows its
  **source** with line numbers (read-only, read from the target), scrolled to the symbol, with
  highlights: failure lines (red), changed lines since the last run (blue, from snapshots), static
  diagnostics (orange/yellow markers with the message on hover), lines executed by the failing test
  when coverage exists (subtle). Above the code: callers, callees and HTTP links as clickable chips.
  Large files load in chunks; binary files are refused.
- **Map drill-down that explains itself**: on the architecture level each package circle shows its
  file count; a hint "Double-click a package to open it · Esc to go back"; double-click opens it at
  file level, again at symbol level; the breadcrumb shows where you are; "How much is drawn" gains a
  one-line explanation per choice.
- The missing-grammar banner appears **only** for code languages whose grammar is missing; data and
  markup files (css, csv, diff, html, json, markdown, toml, vimdoc, yaml, xml) are listed once,
  informationally, in the project's info popover, never as a warning.
- `GET /api/source?path=&start=&end=` with path validation (inside the target, indexed or text,
  no `..`, size caps) and the usual Host/origin protection.

## §7 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §8 Manual check on this Windows machine (required)

Use the installed app (`synapse stop`, then start the Desktop shortcut so the editable install
picks up the new code).

1. Open Encomm-Kalhas. Start **Full suite**. While it runs, for 60 seconds: switch between
   Projects, the project, Models and Setup; record the response time of `/api/projects` and the
   project status endpoint every second (a small PowerShell or Python loop) and report max and
   median. Confirm (process list with window titles) that **no console window** appeared.
2. Press **Cancel**; report how long until the run is cancelled and that no test process remains.
3. Start the full suite again and press **Quit**; report the time until the server process is gone
   and that no child process remains.
4. Screenshots into `handoffs/P9/`: `explorer.png` (Explorer + code viewer on a Kalhas function with
   callers/callees), `progress.png` (a run in progress), `models.png` (the Models page with the
   Add-a-model cards), `nav.png` (the top bar on the Models page showing the way back to Projects).
5. `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short` before and after: identical.

## §9 Report

Write `handoffs/P9/P9_REPORT.md` and print the same text: status per section, preflight, files, the
last line of each gate, the manual check with the timings, choices, limitations, what did not work.
