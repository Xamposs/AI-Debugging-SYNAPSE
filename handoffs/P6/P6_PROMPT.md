# P6 — review fixes, diagnosis modes 1/2/3, reproduction tests, untested changes

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. P4 and P5 are done and reviewed. An independent reviewer
re-verifies everything, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`,
`handoffs/P4/P4_REPORT.md`, `handoffs/P5/P5_REPORT.md`, `live/watcher.py`, `problems.py`,
`checks/`, `graph/http_links.py`, `diagnosis/`, `bench_diagnosis.py`, `analysis.py`, `check.py`,
`web/`.

Do the sections in order; finish each (with tests, green gates) before the next. If you run out of
time, the report says which sections are complete. If two requirements truly conflict, stop and
report it.

## Rules

- No git writes. Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`,
  `.gitignore`, `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report). New test data under `tests/data/` or `tmp_path`.
- No new dependencies; fake tools and fake models in tests; the target stays read-only; events
  append-only; no `skip`, `xfail`, `noqa`, `type: ignore`; LF. Do not stop for ambiguity; list
  choices in the report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P5: static checks, cross-language edges, runtime errors; P6 inputs`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Fixes from the review

1. **Watcher feedback loop on Linux (serious).** The reviewer ran the suite on Linux:
   `tests/test_checks.py::test_hub_runs_checks_on_start_and_non_node_change` fails every time.
   Cause, reproduced: with watchdog 7.1 on Linux (inotify), a pure **read** of a file emits
   `opened` and `closed_no_write` events; `_Handler.on_any_event` wakes the worker for them, so every
   indexing pass (which reads files) wakes the next one. A probe counted 13 passes in 3 s after a
   single edit, and it never stops (busy loop, checks rescheduled forever). Windows does not emit
   these events, so it was invisible there. Fix: wake only for `created`, `modified`, `deleted`,
   `moved` and `closed` (write) events. Add a test that starts a real `LiveIndexer` on a temporary
   tree, makes one edit and asserts that the number of passes settles (for example ≤ 2 within 3 s
   and no new pass in the following 2 s). The failing test above must pass on Linux; state in the
   report that Linux behaviour was reasoned about, since you run on Windows.
2. **Problems grouping.** In the P4 manual run, `test_total` and `test_average` failed because of
   the same culprit change (`calc/core.py::add_all`, seq 8) but became two problems, both with
   `root_node: null`. `problems.py` groups by culprit only when a failure has **no frames at all**;
   these failures had frames, all inside the test file. Group by culprit change whenever there is
   no **non-test** frame. When a problem has no root node from frames, its `root_node` is the node
   of its top culprit change. Test with exactly that scenario.
3. **Ruff severity.** All Ruff findings currently become errors, so a style finding makes
   `synapse check` report `broken`. Errors only for codes that mean broken code: `E9*` (syntax),
   `F821`, `F822`, `F823`, `F63*`, `F7*`, `F82*`, `PLE*`; everything else is a warning. Make the
   error-code list configurable in `checks.json`.
4. **HTTP calls through wrappers.** On the real repository P5 found 69 routes and **0** edges: the
   frontend calls `fetch(path, options)` inside its own helper. Add, per JS/TS file and project:
   - a **wrapper** is a function whose parameter flows directly into the URL argument of
     `fetch`/`axios`/`$.ajax` (the parameter itself, or a template/concatenation of a constant and
     the parameter); the call sites of the wrapper with a literal / template / concatenated first
     argument become HTTP calls (one level of wrapping, and wrappers of wrappers up to 3 levels);
   - module-level string constants (`const API = "/api"`, `const BASE = API + "/v1"`) are resolved
     inside templates and concatenations;
   - the wrapper's method argument (`{method: "POST"}` literal) when present.
   Tests with a helper like `async function api(path, options) { return fetch(path, options) }`
   and `api("/api/items/" + id, {method: "DELETE"})`. Manual check: report the number of edges on
   Encomm-Kalhas afterwards and 10 examples.

## §2 Diagnosis modes chosen per run

The user chooses, for each diagnosis, how many models work on it. Roles in `llm.json` stay the pool
of models; the mode decides how they are used.

| Mode | Models | Protocol |
|---|---|---|
| `single` | a | answer, verify, one self-review round with the verdict |
| `pair` | a, b | the current P2B protocol without arbiter (review rounds; `disagreed` at the end) |
| `pair_arbiter` | a, b, arbiter | the current full protocol |
| `panel` | a, b, arbiter as a third **independent** diagnoser | all three answer independently and in parallel; every patch is verified; a `fixed` patch wins (smallest, then role order); otherwise one review round where each sees the other two answers and all verdicts; otherwise the **majority** root cause (2 of 3) gives status `majority_unverified` with the best verdict's patch among those that agree; no majority → `disagreed` |

- Default mode = the largest the configured roles allow (`pair_arbiter` when all three exist).
  `llm.json` gains `default_mode`.
- Diagnose panel: a mode selector with, for each mode, the maximum number of model calls; modes
  whose roles are not configured are disabled with the reason. `POST /api/diagnose` takes `mode`;
  CLI `synapse diagnose --mode`; MCP `synapse_diagnose(mode=...)`.
- `result.json` records the mode; the status sentences gain `majority_unverified`
  ("Two of three models blame the same code; no patch was proven").
- Bench: `--diagnose-mode` accepts the four modes and `compare` runs all available modes on every
  mutant and reports them side by side.
- Tests for every mode and the panel's majority and no-majority cases.

## §3 Reproduction tests

A patch that makes the existing failing tests pass is good evidence. A test that **fails before the
fix and passes after it** is stronger, and for runtime problems (no failing test) it is the only
way to prove a fix.

- Answer schema gains optional `repro_test: {"path": "<new test file path>", "content": "..."}`.
  The path must be a **new** file inside an existing test directory of the target (or `tests/` when
  none exists) with a test-file name for the language (`test_*.py`, `*.test.ts`, `*_test.go`, ...).
  It may never overwrite or touch an existing file.
- `SYSTEM_RULES` ask for a minimal reproduction test for the reported failure (always for runtime
  problems, optional otherwise).
- Verification in the work copy: (1) add the repro test **without** the patch and run it → it must
  fail (otherwise `repro_not_failing`); (2) apply the patch and run the repro test plus the selected
  tests → the repro test must pass. Verdicts gain `fixed_with_repro` (all previously failing tests
  pass, the repro test fails before and passes after, no regression), ranked above `fixed` in every
  choice. For runtime problems, `fixed_with_repro` counts as proven (`verified`).
- The repro test is shown in the Diagnose panel with **Copy** and is included in **Copy for agent**
  ("add this test as well"). SYNAPSE never writes it into the target.
- Python (pytest) and JS/TS (vitest/jest) are required; other adapters run it when their selection
  supports single files, else `repro_unsupported`.
- Tests: a repro test that fails before and passes after; one that already passes before
  (`repro_not_failing`); one trying to overwrite an existing test (rejected); a runtime problem
  proven by a repro test.

## §4 Untested changes

- After every watcher pass, compute the changed nodes (functions/methods) that **no test reaches**:
  not covered by any test (Python coverage) and not reachable from any test node through static
  calls, references or `http` edges within 6 steps. These are `untested` changes.
- Event `untested.updated` with the list; UI: a grey dashed ring on such nodes and a section
  "Changed but untested" in the side panel (click → focus); `synapse check` lists them as
  **warnings** (they never make it `broken`); MCP `synapse_untested()`.
- Tests: a changed function reached only through an `http` edge counts as tested; an unreferenced
  new function is untested; coverage beats static reachability when both exist.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Manual check

1. Encomm-Kalhas (read-only; `git status --short` before and after identical): the number of
   `http` edges after §1.4, 10 examples, unmatched routes and calls; one static-check pass and the
   Ruff error/warning split after §1.3.
2. On a temporary copy of `tests/fixtures/py_failing`, with fake models: one diagnosis per mode,
   the status of each; one diagnosis where a model supplies a repro test, with its verdict.
3. A screenshot of the Diagnose panel with the mode selector and a repro test, saved as
   `handoffs/P6/diagnose.png`.

## §7 Report

Write `handoffs/P6/P6_REPORT.md` and print the same text: status per section, preflight, files, the
last line of each gate, the manual check, choices, what did not work.
