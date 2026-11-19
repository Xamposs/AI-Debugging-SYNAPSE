# P9E — owner feedback round 5: large suites, real-state problems, live feed, current models, polish

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. An independent reviewer re-verifies everything, so report facts,
not intentions. If your model changes or you hit a usage limit, stop, update the report with what is
complete, and say so.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`,
`handoffs/P9D/P9D_REPORT.md`. Open only the files you edit.

**Environment (this Windows machine):** unset `PYTHONPATH` and `PYTHONHOME` before `uv run`; Git
for Windows first on PATH; fresh pytest temp root; system Node at `C:\Program Files\nodejs\`; never
the Hermes Node.

**What the owner saw today on Encomm-Kalhas (482 files, a suite of several thousand tests that needs
more than 20 minutes), with the installed app on his real state directory:**

1. He ran **Full suite**. After 20 minutes: amber banner "Could not run: test run timed out after
   1200s", header "Last run: 0 tests, 0 failed". Cause found by the reviewer:
   `runner/adapters.py` `DEFAULT_TIMEOUT_S = 1200.0` kills every run after 20 minutes, and the
   results collected so far are thrown away. "Could not run" is also wrong: it ran for 20 minutes.
2. The header still says **41 PROBLEMS** (in a **green** badge). These are the 41 pre-existing mypy
   errors. P9D's baseline made them 0 in Codex's isolated check, but **not in the owner's real
   state**. The state was upgraded by the new code (the timeout banner is P9D code), so the baseline
   upgrade path or the problems snapshot is wrong for real, pre-existing state.
3. **Live feed** (right sidebar) is empty and gives no hint why.
4. The model picker lists only what `codex debug models --bundled` returns: the catalog **bundled in
   the installed Codex CLI**, which is old (codex-cli 0.154 here while npm has 0.169). Newer models
   the owner uses are missing. Labels repeat themselves:
   "gpt-5.6-sol · ChatGPT / Codex subscription · gpt-5.6-sol".

Do the sections in order; finish each (tests, green gates) before the next.

## Rules

As in P9D (no git writes; do-not-edit list including `AGENTS.md` and `docs/**`; no new Python
dependencies; every subprocess through `proc.py`; no blocking work on the event loop; target
read-only; events append-only; no `skip`, `xfail`, `noqa`, `type: ignore`; LF; mypy clean on Windows
and `--platform linux`).

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P9D: test results, baselines, labels, subscriptions; P9E inputs`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Large suites

- A run the **user starts** (any menu entry) has **no time limit by default**. A project setting
  "Stop a test run after" with choices Never (default) · 10 · 30 · 60 · 120 minutes, shown in the
  Run tests menu footer. **Auto-run** of affected tests keeps a limit (default 10 minutes, same
  setting style).
- When a limit stops a run, or the user cancels: keep and store every result received so far
  (pytest streams them; for other adapters parse whatever report files exist), finish the run as
  `stopped` with the reason, and show: grey/amber banner "Stopped after 20 min (time limit) — 1 412
  tests ran, 0 failed" with **Run again without limit** and **Show log**. "Could not run" is only for
  runs that never started a test (tool missing, configure/build failure, collection error).
- Header "Last run" shows the partial counts for a stopped run ("Last run: stopped after 1 412 tests,
  0 failed · 20 min ago").
- Tests: no default limit on user runs; auto-run limit; partial results kept and counted after a
  limit stop and after cancel; banner texts for stopped vs could-not-run.

## §2 Problems on the owner's real state

- Reproduce first: build a state directory the way an **older** SYNAPSE left it (checker runs and
  static problems recorded before P9D's baseline existed, a `problems.updated` snapshot listing
  them), open it with the current code, and observe the 41-style result. Then find and fix the cause
  (for example: the legacy baseline only applied on the next checker run, or the problems snapshot
  is not recomputed after the baseline is established). On start-up and after any baseline change
  the problems must be recomputed and a new `problems.updated` appended.
- The status badge colour follows the content: green only for 0 problems, amber for problems
  without failing tests, red when tests fail.
- Verify on the **owner's real state** for Encomm-Kalhas (`%LOCALAPPDATA%\synapse\<id>`): after
  restarting the app, static problems are 0 and the 41 mypy findings appear as baseline in Checks.
  Back up the state directory (copy) before the first start with new code and report the backup path.
- Tests: the legacy-state reproduction above, before/after.

## §3 Live feed that explains itself

- On open, the Live feed loads the **last 200 events** of all kinds (newest first): test runs
  started/finished/stopped (with counts), checks finished (new/fixed counts), problems updated,
  diagnoses, runtime errors, culprit isolation, code changes (node changed, with diff link). Each row:
  time, icon, one short sentence, click → the relevant panel or node. New events arrive live.
- Empty state: "Nothing has happened yet. Edits by you or your agents, test runs and checks appear
  here."
- Tests for the event-to-row mapping and the initial load endpoint.

## §4 Current models

- Codex: list models from the CLI's **live** catalog (check `codex debug models --help` and
  `codex --help` for a non-bundled / refreshed listing); use `--bundled` only as fallback. Add a
  **Refresh models** button per account (re-lists and re-syncs). Keep "Add custom model…" so the
  owner can type any model id the CLI accepts.
- **Update available**: compare the installed version of each official CLI with
  `npm view <package> version` (only when the Models page is opened or Refresh is pressed; this is a
  user action) and show "Update available (0.154 → 0.169)" with an **Update** button that runs the
  same confirmed npm install flow (AGENTS rule 2 covers it: same four packages, explicit
  confirmation). Codex is installed outside the SYNAPSE prefix here (`…\Programs\OpenAI\Codex`):
  for a CLI SYNAPSE did not install, show the vendor's update instruction with Copy instead of
  updating it.
- Labels: inside the account group show only the model id ("gpt-5.6-sol"); the chip and tooltips
  show "gpt-5.6-sol · ChatGPT / Codex".
- Tests with fake CLIs: live listing preferred over bundled, refresh re-syncs, update offered only
  for SYNAPSE-installed tools, label format.

## §5 Polish (reviewer list)

- Diagnosis result when the winning root cause is inside a test file and no patch is allowed:
  "The model thinks the test itself is wrong (`<test id>`). SYNAPSE never changes tests — check the
  test." instead of "No patch could be proven". Suppress a reproduction test that only calls the
  failing test.
- Tests tab rows: test name in bold, file path small and truncated with tooltip, relative time
  ("5 min ago"), duration; no raw ISO timestamps.
- Gemini row: when the Gemini CLI reports that individual Google accounts are not supported, show
  "Google no longer allows this CLI for personal Google accounts. Use a Gemini API key instead" with a
  button that opens the API-key section with the Gemini card selected.

## §6 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
uv run mypy --platform linux src tests
```

## §7 Manual check on this Windows machine (real app, real state)

1. Back up, restart, open Encomm-Kalhas: static problems 0, badge colour correct, Checks shows the
   baseline. `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short` identical before/after.
2. Kalhas Full suite with the limit set to **2 minutes** (to prove §1 quickly): the stopped banner
   with the partial counts; then set it back to Never.
3. Live feed shows the history.
4. Models: Refresh Codex; report the models listed and whether an update was offered.
5. Headless Edge screenshots into `handoffs/P9E/`: `kalhas-header.png`, `stopped.png`,
   `live-feed.png`, `models.png`, `tests-tab.png`.

## §8 Report

Write `handoffs/P9E/P9E_REPORT.md` and print the same text: status per section, preflight, files, the
last line of each gate, the manual check, choices, limitations, what did not work.
