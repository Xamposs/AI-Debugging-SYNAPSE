# P4 — which failures are real problems: triage, culprit changes, problems, agent gate

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. An independent reviewer re-verifies everything, so report facts,
not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, `analysis.py`,
`runner/run.py`, `live/watcher.py`, `store.py`, `diagnosis/context.py`, `mcp_server.py`,
`server/`, `web/app.js`.

**Why.** A red test is not automatically a bug in the code. Today SYNAPSE shows every failing test
the same way. The owner needs to know, for each failure: did a recent change break it (and which
change), is it flaky, is it the environment, or has it always failed; and 30 failing tests caused by
one bug must appear as **one problem**, not 30. Agents need one call that says "your edits broke
these tests, here is the change that did it".

Do the sections in order; finish each (with tests, green gates) before the next. If you run out of
time, the report says which sections are complete.

## Rules

- No git writes. Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`,
  `.gitignore`, `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report). New test data under `tests/data/` or `tmp_path`.
- No new dependencies. No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings. Existing tests
  keep passing. Events stay append-only. Do not stop for ambiguity; list choices in the report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P4 amended after block; P5 inputs`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Change snapshots (`live/snapshots.py`)

To say *what* a change was, SYNAPSE must keep the before/after text.

- **Amended by the reviewer after the first attempt was blocked** (S01/S02 acceptance tests pin
  that indexing passes produce exactly one `graph.indexed` event each; they stay unchanged).
  Snapshots **never add events**. On every indexing pass and every watcher pass, store the content
  of new or changed text files (≤ 1 MB) as content-addressed blobs (`sha256`, zlib-compressed) in
  `state_dir/blobs/`; a table `file_versions(seq, path, blob_sha | NULL for deleted)` links each
  version to the `seq` of the event that already records that pass (`graph.indexed` for an indexing
  pass, `file.changed` / `node.changed` for a watcher pass). The first indexing pass snapshots every
  indexed text file, which gives every later change its "before" version.
- `node.changed` payloads gain `before_sha` / `after_sha` of the file versions.
- `change_diff(state, seq)` returns the unified diff of that change limited to the node's lines.
- Retention: a size cap (default 300 MB, `state.json` setting); when exceeded, delete the oldest
  blobs not referenced by the last 2 000 changes; the diff of a pruned change says so.
- `GET /api/changes/{seq}/diff`. The live feed shows a "diff" link per change.

## §2 Triage per current failure (`triage.py`)

For every current failure compute, deterministically and in this precedence:

1. `environment` — the failure is not about the code: import/collection errors of third-party
   modules (`ModuleNotFoundError`/`ImportError` naming a module that is not in the graph), missing
   tool or file outside the repository, timeouts of the whole run, connection refused,
   permission denied, out of memory, `ClassNotFoundException` for a class not in the graph,
   `cannot find package` for an external Go module, linker errors for external libraries. Patterns
   live in one table per language, with a test per pattern.
2. `flaky` — after a run with new failures, SYNAPSE re-runs those failing tests once (setting
   `rerun_failed`, default 1, 0 disables) with no file change in between; a test that passes on the
   rerun is `flaky`. A test that flipped pass/fail ≥ 2 times in its last 10 runs **without** any
   `node.changed` between the flips is also `flaky`. Flaky tests stay listed but do not count as
   failing in the header, do not trigger auto-diagnosis, and show their flip history.
3. `regression` — the test passed in an earlier run and fails now. Record `introduced_in` (the first
   failing run after the last passing one) and the **culprit changes**: the `node.changed` events
   between that last passing run and `introduced_in`, kept only if the node is on the failure path,
   covered by the test, or reachable from the test through static calls (≤ 6 steps); ranked by
   (on failure path, covered, distance, most recent). Each culprit carries its diff (§1).
4. `pre_existing` — failing in every known run of that test.
5. `new_test` — a test seen for the first time and failing.

Plus `test_suspect: true` when every frame of the failure is inside test files and the test file
itself is among the culprit changes (the test may be wrong, not the code).

## §3 Problems (grouping)

Group current non-flaky failures into **problems**: same deepest non-test frame node, or (when
there is no frame) same culprit change, or otherwise one problem per test. A problem has: id
(stable hash of its key), kind (the strongest triage of its tests, in the precedence above, with
`regression` first in importance), the failing tests, the root node, the top culprit change, and a
severity score = (regression ? 2 : 1) × (number of failing tests) × (1 + log2(1 + callers of the
root node)). Problems are sorted by severity.

- `GET /api/problems`; event `problems.updated` after every run.
- UI: the Failures panel becomes **Problems**: one card per problem with a triage badge
  (regression / environment / pre-existing / new test / test suspect), "N tests", the root node
  (click → focus), the culprit change ("changed 14:32 — `calc/core.py::checked`", click → diff), and
  a collapsible list of its tests; flaky tests in a separate collapsed "Flaky" group.
- The header shows "N problems (M failing tests)".
- Diagnosis: the context gains the triage, the problem grouping and the culprit diffs (first, they
  are the strongest evidence); `POST /api/diagnose` accepts `problem_id` to diagnose one problem;
  auto-diagnosis runs only for `regression` and `new_test` problems, once per problem id.

## §4 Timeline

`GET /api/runs?limit=50` returns runs with totals, problems count and the changes between each run
and the previous one. UI: a horizontal timeline strip under the header — one mark per run, red or
green, change ticks between runs; clicking a run shows its failures, problems and the changes that
preceded it.

## §5 Agent gate

- `synapse check <path> [--since <seq>] [--json] [--timeout S]`: waits until the watcher has settled
  (no change for 2 s) and any running test run has finished, runs the tests affected by the changes
  since `--since` (default: since the previous `check`, stored per state), and prints the verdict:
  `clean` (no regression and no new failing test), `broken` (with the problems, their culprit changes
  and diffs), or `unknown` (no tests selected, or the run hit the cap / timeout). Exit codes 0 / 1 /
  2. It never edits files.
- MCP tool `synapse_check(since_seq: int | None)` with the same result as JSON, and
  `synapse_problems()`.
- README section "Make your agent check its own work": a paragraph to paste into a project's
  `AGENTS.md` / `CLAUDE.md`: "Before you finish a task, call `synapse_check`. If it reports
  `broken`, fix the regressions it lists (or explain why the test is wrong) and call it again."

## §5B Root cause outside the context (found by the reviewer in P3B)

In the P3B benchmark one mutant could not be diagnosed: the mutated function was not in the context
(it was neither on the failure path nor in the top 5 suspects), so both answers were rejected, and
the record said `invalid JSON answer` although the JSON was valid.

- The context also lists, without source, every node reachable from the failure-path nodes through
  static calls within 2 steps and the top 15 suspects ("Other candidates: id, file:line").
- `root_cause_node` may be **any indexed node**. If its source is not in the context, the model
  gets one extra turn in the same round with that node's source appended ("Source you asked
  about") and answers again; this turn does not count as a review round.
- Rejection reasons are precise: `invalid_json`, `schema_error: <field>`, `unknown_node`,
  `provider_error`. Tests for each.

## §6 Tests

Every section has tests, among them: blob dedupe, pruning and `change_diff`; each triage class
(including a flaky test scripted to fail once then pass, and a regression with two candidate changes
where only one is on the failure path); `test_suspect`; grouping of three tests with the same deepest
frame into one problem and their severity; `/api/problems`, `/api/runs`; `synapse check` exit codes
for clean, broken and unknown, through the CLI; MCP `synapse_check`; auto-diagnosis only for
regressions; the S05–S07 acceptance tests unchanged.

## §7 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §8 Manual check

Copy `tests/fixtures/py_failing` to a temporary directory, start `synapse serve` on it, then:
edit `calc/core.py` to break `add_all` (a regression), wait for the run, run `synapse check --json`,
and paste: the problems JSON, the culprit diff, and the check verdict and exit code. Then revert the
edit and show `clean`. Take one screenshot of the Problems panel and the timeline (Playwright,
headless) and save it next to your report as `handoffs/P4/problems.png`.

## §9 Report

Write `handoffs/P4/P4_REPORT.md` and print the same text: status per section, preflight, files, the
last line of each gate, the manual check, choices, what did not work.
