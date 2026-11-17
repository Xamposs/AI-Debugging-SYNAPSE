# P9D — finish P9C and owner feedback round 4: results you can see, models you can pick

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. An independent reviewer re-verifies everything, so report facts,
not intentions. If your model changes or you hit a usage limit, stop, write the report with what is
complete, and say so.

Read first: `AGENTS.md` (rule 2 now allows installing exactly the four official CLIs after an
explicit confirmation), `docs/decisions/ADR-001-synapse-architecture.md`,
`handoffs/P9C/P9C_PROMPT.md` and `handoffs/P9C/P9C_REPORT.md` (P9C stopped half-way; its partial
work is committed), `llm/`, `server/hub.py`, `server/tests.py`, `runner/`, `web/` (all files).

**Environment notes for this Windows machine** (learned in P9C): unset `PYTHONPATH` and
`PYTHONHOME` before `uv run` (an agent host may inject its own); put Git for Windows first on PATH;
use a fresh pytest temp root (`--basetemp` or `TEMP`/`TMP`). System Node.js 26 is at
`C:\Program Files\nodejs\` (npm `npm.cmd` there); never use or depend on the Hermes-bundled Node
under `%LOCALAPPDATA%\hermes\node`. The owner approved installing `@google/gemini-cli` and
`@qwen-code/qwen-code` with that npm into the SYNAPSE prefix
`%LOCALAPPDATA%\synapse\npm` — do it without asking again. Claude Code was previously installed
only inside the Hermes Node prefix, so SYNAPSE now correctly reports it "Not installed"; installing
`@anthropic-ai/claude-code` the same way is also approved.

**What the owner saw on a small Maven project (FlowForge, 38 tests), screenshots reviewed:**

1. Run tests → **Affected tests** and **Failed tests** printed "no affected tests to run" / "no failed
   tests to run" in **red** under the menu. He read it as a failure.
2. **Full suite** showed "Running full suite — 0 tests · 3 sec", then only the small header text
   "Last run: 38 tests, 0 failed · 17 sec ago". He saw no result at all: no summary, no list of
   tests, nothing on the map.
3. Models: **ChatGPT / Codex Connected ✓**, yet **no Codex model can be chosen** anywhere: the
   central "Model A" and the project AI panel show only "None", and the project chip says
   "AI: Add a model first".
4. Architecture labels on Java projects are full paths (`src/main/java/io/flowforge/anal…`) and
   overlap ("6 filessrc/main/…"); "1,940 unresolved refs" is shown without explanation.

Do the sections in order; finish each (tests, green gates) before the next. Limitations go in the
report and you continue. Stop only for a true requirement conflict.

## Rules

As in P9C (no git writes; do-not-edit list including `AGENTS.md` and `docs/**`; no new Python
dependencies; every subprocess through `proc.py`; no blocking work on the event loop; target
read-only; events append-only; no `skip`, `xfail`, `noqa`, `type: ignore`; LF; mypy clean on
Windows and `--platform linux`).

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P9C part 1 (partial); P9D inputs`.
2. `git status --short` → empty.
3. `uv run pytest` passes (with the environment notes above).

## §1 Subscriptions give you models immediately

- When an account becomes **Connected** (and for every account already connected at start-up), its
  models appear **automatically** in every model picker (central roles and every project's AI panel),
  grouped under the account ("ChatGPT / Codex subscription"), without any manual "save" step.
- Model list per CLI: use the tool's own listing when it has one (check `--help` of each installed
  tool, e.g. a `models` subcommand or a config file the tool documents); otherwise a curated list per
  preset kept in one table in `llm/cli.py`, plus "Add custom model…". The default model of each
  account is pre-selected.
- When the central configuration has **no** role A and an account connects, set role A to that
  account's default model and the default mode to `single`, so "AI: Add a model first" disappears
  on its own. Never overwrite roles the user already set.
- Tests: connecting a fake account fills the pickers; existing roles are kept; the project AI panel
  lists the account's models.

## §2 Finish P9C §2 and §3

Exactly as `handoffs/P9C/P9C_PROMPT.md` §2 (one-click install → browser sign-in → status polling →
Connected) and §3 (Gemini and Qwen answer adapters with stdin prompts, empty working directory, tools
off or `restricted: partial`). Install Gemini, Qwen and Claude Code for real with the system npm into
the SYNAPSE prefix. Sign-in needs the owner in the browser: start it, report the state, and do not
wait more than 10 minutes per tool.

## §3 Test runs you can see

- **Menu**: an option with nothing to run is shown disabled with a neutral grey reason on the same
  row ("Nothing changed since the last run", "No failing tests"); no red text unless something
  actually failed.
- **Progress for tools without per-test streaming** (Maven, Gradle, .NET, CTest, Go before the
  JSON ends): show "Running full suite with Maven… 17 s (results arrive when Maven finishes)" instead
  of "0 tests".
- **Result summary** after every run, visible without hunting: a banner under the header that stays
  until dismissed or until the next run: green "Full suite passed — 38 tests · 0 failed · 17 s", red
  "Full suite: 2 failed of 38 — see Problems", grey "Cancelled after 1 382 tests", amber "Could not
  run: <one-line reason>" (with "Show log").
- **Tests tab** in the right sidebar (next to Problems): every known test with status icon, duration
  and last run time; filters All · Failed · Passed · Skipped; search; click → focus the test node and
  open its source; a "Show log" link for the last run's output (tail, scrollable).
- **Map**: after a run, test nodes and the files/packages containing tests get a thin status ring
  (green passed, red failed, grey skipped) at every zoom level, aggregated per package/file (red wins).
- Tests for each banner type, the disabled menu reasons, the Tests tab API
  (`GET /api/tests/list?status=&q=`), aggregation of status rings.

## §4 Finish P9C §4 and §5

Exactly as `handoffs/P9C/P9C_PROMPT.md` §4 (static-check baseline, reset, upgrade of existing
projects) and §5 (Linux `CREATE_NO_WINDOW` portability, label collisions, Explorer kind + name on one
line). In addition:

- **Short package labels**: strip the longest common source-root prefix from package labels at the
  architecture level (e.g. `src/main/java/io/flowforge/` → `analysis`, `metrics`; `src/` for Python
  and JS projects), keep the full path in the tooltip and the breadcrumb.
- **Unresolved refs**: move the count into the Map key with one sentence ("Calls to code outside
  the project or that SYNAPSE could not resolve; not errors") instead of the headline stats row.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
uv run mypy --platform linux src tests
```

## §6 Manual check on this Windows machine

1. Models: Codex Connected with its models selectable in a project's AI panel; Claude, Gemini, Qwen
   installed into the SYNAPSE prefix and their state after the sign-in attempt.
2. **FlowForge** (the owner's small Maven project, already in his project list; read-only,
   `git status --short` identical before and after): run Full suite and screenshot the passed banner,
   the Tests tab and the map rings. Then make a test fail **in a temporary copy** of FlowForge (never
   in the original), add the copy as a project, run, and screenshot the failed banner, Problems, the
   red rings, and a Diagnose with the Codex model (report status and time). Remove the copy project
   afterwards.
3. Encomm-Kalhas (read-only): static-check problems are 0 with the baseline shown in Checks.
4. Headless Edge screenshots into `handoffs/P9D/`: `models.png`, `ai-panel.png`, `passed.png`,
   `tests-tab.png`, `failed.png`, `diagnose.png`, `checks-baseline.png`, `labels.png`.

## §7 Report

Write `handoffs/P9D/P9D_REPORT.md` and print the same text: status per section, preflight, files,
the last line of each gate, the manual check, which CLI adapters were verified for real, choices,
limitations, what did not work.
