# P9B — owner feedback round 2: subscription accounts, per-project models, visible diagnosis modes, layout, project picking

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. An independent reviewer re-verifies everything, so report facts,
not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, `handoffs/P9/P9_REPORT.md`,
`projects.py`, `llm/`, `diagnosis/consensus.py`, `server/hub.py`, `server/diagnosis.py`, `web/`
(all files).

**Owner feedback after using P9 on his machine** (screenshots were reviewed):

1. He wants to use his **subscriptions** (ChatGPT/Codex, Claude, Z.AI GLM, Google Gemini, Qwen)
   like in the Hermes desktop app ("connect an account", a verification code / browser sign-in, then
   it just works), and keep API keys as an alternative.
2. He picked a folder in the project picker and ended up with a project **`C:\Users\xampos`**
   (his home folder): `0 files · 0 symbols · ERROR`. Adding a home folder or a drive root must not
   silently create a broken project, and an error must say what is wrong.
3. Models should be configured **once, centrally** (all providers, all models, like Hermes), and
   **each project chooses** its own models and how many work on a diagnosis.
4. He could not find, inside a project, where to choose **1 / 2 / 2 + referee / 3 models**.
5. The **Explorer** sits on top of the left legend panel (it covers the legend's search box and
   looks stuck to the edge). The layout must not overlap.
6. Seen by the reviewer: the Explorer tree draws each disclosure arrow on its own line above the
   file name, and files at the project root appear under an empty-named folder; after a cancelled
   run the header says "Last run: 1,382 tests, 0 failed" (it must say it was cancelled); "coverage
   0 tests" is unclear.

Do the sections in order; finish each (tests, green gates) before the next. Limitations go in the
report and you continue. Stop only for a true requirement conflict.

## Rules

- No git writes. Do not edit: `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `AGENTS.md`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report and screenshots). No new dependencies. Every subprocess through `proc.py`;
  no blocking work on the event loop (P9 rules). Target read-only; events append-only; no `skip`,
  `xfail`, `noqa`, `type: ignore`; LF. **mypy must pass on Linux too**: guard Windows-only
  attributes (`subprocess.CREATE_NO_WINDOW`, `ctypes.WinDLL`, ...) with `sys.platform == "win32"`
  checks that mypy understands (the reviewer's Linux run found 6 errors in `proc.py`,
  `tests/test_proc.py`, `tests/test_server_responsiveness.py`).

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P9B inputs`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Subscription accounts through the official CLIs

**Policy (decided by the reviewer):** SYNAPSE uses a subscription **only through the provider's own
official command-line tool**, which owns the sign-in and the tokens. SYNAPSE never reads, copies or
replays another program's OAuth tokens and never calls private endpoints with them (that breaks the
providers' terms, and Anthropic already blocks it: Hermes itself labels direct Anthropic OAuth as
"Required Extra Usage Credits"). Each user signs in with their own account on their own machine.

New provider kind `cli` with these presets. **Before writing each adapter, run the tool's `--help`
(and the login/status subcommands' help) on this machine and use the exact flags it has; the flags
below are the expected shape, not a guarantee.** For tools not installed here, implement from their
documentation, mark them "not verified on this machine" in the report, and still test them with fake
executables.

| Preset | Tool | Sign-in (opened by SYNAPSE) | Status check | One answer, non-interactive, no tools |
|---|---|---|---|---|
| ChatGPT / Codex subscription | `codex` | `codex login` (browser) or its device-code variant | `codex login status` | `codex exec` with read-only sandbox, no git-repo check, model flag, prompt from **stdin** |
| Claude subscription | `claude` (Claude Code) | `claude` sign-in flow (`/login` or `claude setup-token`, whichever the installed version offers) | its auth status command | `claude -p` with model flag, JSON output, **no tools allowed**, prompt from stdin |
| Google Gemini (Google account) | `gemini` (Gemini CLI) | first-run Google sign-in | a trivial `-p` call | `gemini -p` with model flag, prompt from stdin |
| Qwen (qwen.ai account) | `qwen` (Qwen Code) | its OAuth sign-in | a trivial `-p` call | `qwen -p`, prompt from stdin |

Plus **Z.AI GLM Coding Plan** as an API preset (the plan is used with a key, not a CLI): kind
`anthropic` with base URL `https://api.z.ai/api/anthropic` and an OpenAI-compatible alternative
`https://api.z.ai/api/coding/paas/v4`; check both URLs against Z.AI's documentation and keep the one
that is documented for the coding plan.

Requirements for every `cli` provider:

- **Prompt via stdin**, never on the command line (Windows command lines are limited to 8 191
  characters; diagnosis contexts are up to 60 000).
- Run with **working directory = an empty temporary directory** under the state directory and with
  every tool / file-edit capability the CLI offers switched off or in its read-only / plan mode. The
  model only receives the context SYNAPSE sends; patches are still applied and verified by SYNAPSE
  in its work copies.
- Timeouts, process-tree kill on cancel, `CREATE_NO_WINDOW` (through `proc.py`); the answer is the
  CLI's final message (parse its JSON output when available); stderr goes to the diagnosis log,
  redacted.
- **Connect account** in the Models page: SYNAPSE checks whether the tool is installed (if not:
  "Install Codex CLI: `npm i -g @openai/codex`"-style instructions per tool, with Copy), then runs the
  status check; if not signed in, it starts the sign-in. When the tool prints a URL and/or a device
  code, show them in the page with **Open** and **Copy** buttons and poll the status every 3 s
  until signed in (timeout 10 min). When the tool needs an interactive terminal, open **one visible
  terminal window** running only that sign-in command (the single allowed visible console), and poll
  the same way. Show "Connected as …" when the tool reports an identity.
- **Models list** per CLI provider: from the tool when it can list them, otherwise a curated list per
  preset that the user can extend with free text.
- A note under subscription providers: "Uses your subscription's usage limits, shared with your own
  use of this tool."
- Tests with fake `codex` / `claude` / `gemini` / `qwen` executables (Python scripts) covering:
  stdin delivery of a 60 000-character prompt, read-only flags present in argv, working directory
  is an empty temp dir, JSON and plain output parsing, not-installed, not-signed-in, sign-in with a
  printed URL + code, timeout and cancel.

## §2 Central models, per-project choice

- **Central (hub → Models)**: all connected accounts and API providers, each with its model list
  (like Hermes): a searchable model picker grouped by provider, favourites (star), "Add custom
  model…". This is the only place where accounts and keys are managed.
- **Per project (project page → "AI" chip in the project header, always visible)**: shows the current
  choice in one line, e.g. `AI: 2 models + referee · GPT-5.x (Codex) · Claude Sonnet (Claude) ·
  GLM 5 (Z.AI)`. Clicking it opens a small panel: **Models per diagnosis: 1 · 2 · 2 + referee · 3**
  (with the one-line explanation of each and the maximum calls), and one picker per role (A, B,
  referee/third) using the central model picker. Stored per project in that project's state
  directory (`ai.json`); a project without its own choice uses the central default and says so
  ("using default").
- The **Diagnose** button uses the project's choice; its panel shows the mode and the models at the
  top with "Change" (opens the same AI panel). When no model is configured, Diagnose says "Add a model
  first" with a link to Models.
- API: `GET/PUT /p/<id>/api/ai`; diagnosis reads it; CLI `synapse diagnose --mode/--model-a/...`
  overrides for one run. Tests for default fallback, per-project override, invalid model references.

## §3 Picking projects safely

- Refuse to add, with a clear message: a drive root, the user's home folder, the Windows directory,
  Program Files, the SYNAPSE config/state directories, and any folder whose discovery would exceed
  20 000 files (count while walking, stop early) unless the user confirms "Add anyway".
- Warn (one confirmation) when the folder has **no project marker** (`.git`, `pyproject.toml`,
  `package.json`, `go.mod`, `Cargo.toml`, `pom.xml`, `build.gradle*`, `*.sln`, `CMakeLists.txt`,
  `Gemfile`, a source file at the top two levels).
- A project card in `ERROR` shows the reason in one sentence and offers **Retry** and **Remove**;
  the reason comes from the stored indexing error.
- The folder picker opens in the user's Desktop / Documents / last used folder, and shows which
  sub-folders look like projects (marker icon).
- Tests for each refusal, the warning, and the error reason.

## §4 Layout

- **Left sidebar** with two tabs: **Explorer** and **Map key** (the current legend, "how much is
  drawn", untested changes). Resizable (drag handle), collapsible to an icon rail, width remembered
  per viewer (localStorage, wrapped in try/catch). Nothing overlaps: the map canvas starts where the
  sidebar ends.
- **Right sidebar** with tabs: **Problems**, **Suspects**, **Checks**, **Live feed**; the code viewer
  opens as a resizable bottom or right panel that pushes, not covers, the map.
- Explorer tree: arrow and name on one line, indentation per level, root-level files listed at the
  top level (no empty-named folder), keyboard navigation (↑ ↓ ← →, Enter opens), the selected item
  highlighted and kept in sync when a map node is clicked.
- Header: a cancelled run says "Last run: cancelled after 1,382 tests · 200 min ago"; "coverage 0
  tests" becomes "Coverage: not mapped yet (Run tests → Map tests)" or "Coverage: 412 tests mapped".
- Minimum supported window: 1280 × 720 without overlap or horizontal page scroll.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Manual check on this Windows machine

1. Models: connect every subscription tool that is installed here (at least Codex, which the owner
   uses); show the connection state; send one tiny test prompt through each connected one and report
   latency. List the ones not installed.
2. On a temporary copy of `tests/fixtures/py_failing`: set the project's AI to `2 models` using two
   connected subscriptions if available (otherwise one subscription and one fake), run **Diagnose**,
   report status, verdicts and time.
3. Try to add `C:\Users\xampos` and `C:\`: report the messages. Remove the existing broken
   `C:\Users\xampos` project from the owner's registry **only after** printing its entry in the
   report (it was added by mistake; removing it from SYNAPSE's registry does not touch the folder).
4. Screenshots with headless Edge (no extra dependency):
   `msedge --headless=new --disable-gpu --window-size=1600,1000 --screenshot=<path> <url>` into
   `handoffs/P9B/`: `models.png`, `ai-panel.png` (project AI panel open — use a URL hash or a query
   parameter that opens it, add one if needed), `layout.png` (Kalhas with Explorer open and the code
   viewer showing a function), `picker.png` (the refusal message for the home folder).
5. `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short` before and after: identical.

## §7 Report

Write `handoffs/P9B/P9B_REPORT.md` and print the same text: status per section, preflight, files,
the last line of each gate, the manual check, which CLI adapters were verified for real and which
only with fakes, choices, limitations, what did not work.
