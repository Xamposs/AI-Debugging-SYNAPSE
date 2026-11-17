# P9C — owner feedback round 3: one-click account connection, Gemini/Qwen answers, static baseline, small fixes

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. An independent reviewer re-verifies everything, so report facts,
not intentions. If your model changes or you hit a usage limit, stop, write the report with what is
complete, and say so.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`,
`handoffs/P9B/P9B_PROMPT.md`, `handoffs/P9B/P9B_REPORT.md`, `llm/cli.py`, `llm/config.py`,
`web/llm.js`, `web/hub.html`, `checks/`, `problems.py`, `web/explorer.js`, `web/app.js`.

**Owner feedback (screenshots reviewed):** the Models page mixes API cards and subscription cards;
for the subscriptions it says "install …" and stops there. In the Hermes desktop app the same
action opens the browser and connects. He wants that experience: **click → sign in in the browser →
connected**, with API keys as a secondary option.

The P9B policy stays: SYNAPSE uses subscriptions only through each provider's **official CLI**,
which owns sign-in and tokens; SYNAPSE never reads or replays their tokens. What changes is that
SYNAPSE now does every step **for** the user, so it feels like one click.

Do the sections in order; finish each (tests, green gates) before the next. Limitations go in the
report and you continue. Stop only for a true requirement conflict.

## Rules

As in P9B (no git writes; the do-not-edit list including `AGENTS.md` and `docs/**`; no new Python
dependencies; every subprocess through `proc.py`; no blocking work on the event loop; target
read-only; events append-only; no `skip`, `xfail`, `noqa`, `type: ignore`; LF; mypy clean on
Windows **and** `--platform linux`).

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P9C inputs`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Models page: "Connect an account" first, "Use an API key" second

Layout like Hermes' Accounts page:

- **Connect an account** (top): one row per subscription — ChatGPT / Codex, Claude, Google Gemini,
  Qwen — each with its state on the right: `Connected ✓ <account if known>` · `Not signed in` ·
  `Not installed` · `Checking…`, and one primary button whose label follows the state
  (**Connect** / **Install and connect** / **Reconnect**), plus a remove (sign-out is the CLI's job:
  show the CLI's sign-out command with Copy instead of signing out ourselves).
- **Z.AI GLM Coding Plan** sits in this section too, with a key field (that plan works with a key).
- **Use an API key instead** (collapsed by default): the existing API provider cards.
- **Saved models** above both, with search, as today.

## §2 One-click connection flow

On **Install and connect** / **Connect**:

1. **Install when missing.** Check Node.js/npm (`resolve_tool("npm")`); if missing, show "Install
   Node.js LTS from nodejs.org" with an Open button and stop. Otherwise run the official npm package
   install in the background with live progress in the row (verify the package names first with
   `npm view <name> name version`; expected: `@openai/codex`, `@anthropic-ai/claude-code`,
   `@google/gemini-cli`, `@qwen-code/qwen-code`). Use `npm install -g`; if that fails for permissions,
   retry with a user prefix under the SYNAPSE config directory and resolve the tool from there
   (`resolve_tool` must look there too). The user's confirmation is required before installing
   ("SYNAPSE will run: npm install -g @openai/codex — Continue?").
2. **Sign in.** Start the CLI's own sign-in in the background (no visible console) in the mode that
   **opens the browser by itself**; capture its output, and if it prints a URL and/or a device code,
   show them in the row with **Open** / **Copy** as a fallback. Only when a CLI cannot sign in
   without an interactive terminal (verify per tool with its `--help`), open the single allowed
   visible terminal for that command, as in P9B.
3. **Detect success** by polling the status check every 3 s (10 min timeout); then show
   `Connected ✓`, load the model list, pre-select a sensible default model, and create the saved
   model in one go (no separate "Save" step needed; the user can change the model afterwards).

State is kept per tool in the hub; reopening the page shows the current state without re-running
the sign-in. Tests with fake `npm` and fake CLIs: install success, permission failure → user-prefix
retry, Node missing, sign-in that opens a browser (assert the fake was asked to open one), sign-in
that prints URL + code, success detection, timeout, cancel.

## §3 Gemini and Qwen answer adapters

P9B left Gemini and Qwen "fail closed" because their no-tools isolation was not verified. Install
both on this machine through §2 (with the owner's machine as the real test bed), read their help, and
implement the answer path exactly like Codex/Claude: prompt via stdin, empty temporary working
directory, every tool/edit capability off or read-only/plan mode (state the exact flags used in the
report; if a CLI has no way to switch tools off, run it with an empty working directory **and** an
explicit instruction header "Answer only; do not run tools", and mark it `restricted: partial` in the
UI with a one-line explanation). Fake-CLI tests as for Codex/Claude. Real check: one tiny prompt each
after the owner has signed in; if he has not signed in yet, report that and leave them ready.

## §4 Static checks: first run is the baseline

On Encomm-Kalhas the first checker run turned all **41 existing** mypy errors into problems
(`static error · 0 tests`). Problems must come only from errors that appear **after** the baseline:

- The first completed run of each checker per project is stored as its **baseline**; its findings are
  shown in the Checks tab (with a "baseline" label) but create no problems.
- Later runs create a `static_error` problem only for findings new relative to the previous run (as
  P5 specified), with the culprit change.
- A **"Reset baseline"** action in the Checks tab.
- Existing projects whose state already holds problems created from a first run: on upgrade, mark
  that run as the baseline and close those problems (append an event; never edit old events).
- Tests: first run → zero problems; a new error later → one problem with culprit; reset baseline.

## §5 Small fixes

- `tests/test_shortcut.py::test_install_and_remove` fails on Linux (`module 'subprocess' has no
  attribute 'CREATE_NO_WINDOW'` from `proc.py:33` while the test simulates Windows). `proc.py` must
  read Windows-only constants through a function that is safe on every platform (e.g. `getattr` with
  the documented numeric value as fallback) while staying mypy-clean on both platforms.
- Map: symbol labels overlap (seen on a Kalhas file with ~15 functions). Place labels to avoid
  collisions (alternate above/below, shorten with ellipsis plus full name on hover, hide labels of
  small nodes when they would collide; never overlap text).
- Explorer: "function" and the name are on two lines; show a small kind icon/badge and the name on
  one line, with ellipsis and tooltip for long names.

## §6 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
uv run mypy --platform linux src tests
```

## §7 Manual check on this Windows machine

1. Models page: Codex shows `Connected ✓`. Claude: run **Connect** (the owner may need to finish
   sign-in in the browser; if not completed within the session, report the state). Gemini and Qwen:
   **Install and connect** for real, up to the browser step.
2. A temporary copy of `tests/fixtures/py_failing`: Diagnose with 2 models from two different
   subscriptions if two are connected; report status, verdicts, time.
3. Encomm-Kalhas (read-only; `git status --short` identical before and after): after §4, the number of
   problems from static checks must be 0 with the baseline shown in the Checks tab.
4. Headless Edge screenshots into `handoffs/P9C/`: `accounts.png` (Connect an account section with
   states), `checks-baseline.png` (Kalhas Checks tab), `labels.png` (the Kalhas file view with many
   functions, no overlapping labels).

## §8 Report

Write `handoffs/P9C/P9C_REPORT.md` and print the same text: status per section, preflight, files,
the last line of each gate, the manual check, the exact flags used per CLI and which were verified for
real, choices, limitations, what did not work.
