# S06 — which test runs what: tracing, affected tests and suspect heat

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (D6) and the S05 code
(`runner/`, `server/tests.py`, `server/app.py`, `view/aggregate.py`, `web/app.js`).

**Why this slice exists:** in S05 the real repository's full suite (8 911 tests) did not finish in
20 minutes. Running everything on every change is impossible. SYNAPSE must know **which test
executes which function**, run **only the affected tests** after a change, and turn the results
into a **suspiciousness heat** (Ochiai) that points at the likely bug even when the failure is an
assertion inside the test.

**In scope:** a supplied pytest tracing plugin (§1), coverage storage, test status, affected-test
selection, Ochiai suspects, auto-run with selection, the heat and suspects UI, two small S05 fixes.

**Out of scope, do not start:** MCP, coverage for languages other than Python, mutation
benchmarks.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s0*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, **`src/encomm_synapse/runner/synapse_trace.py`**,
  `handoffs/**` (except your report).
- No new dependencies. No external JS library.
- The target stays read-only: the plugin is copied into the **state directory** and put on
  `PYTHONPATH`; nothing is written inside the target.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S05: test runs, failure paths, websocket origin guard; S06 inputs`.
2. `git status --short` → empty.
3. SHA-256 of `src/encomm_synapse/runner/synapse_trace.py` is
   `f32faa1881b024414ed542407d44f40a2fa9f0403ed28f88312f96a2c9c02bce`.
4. `uv run pytest tests/test_acceptance_s06.py` fails only with
   `ModuleNotFoundError: No module named 'encomm_synapse.analysis'`. (`ruff check` may report the
   import order of that file until `analysis.py` exists; that is expected.)

## §0A Small fixes from the S05 review

1. **pytest rootdir.** When the target lives inside another pytest project, pytest picks the outer
   rootdir and the JUnit `classname` no longer matches the target's files. Add the placeholder
   `{root}` (the target's absolute path) and make the default pytest command
   `[{python}, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--rootdir={root}", "--junitxml={junit}"]`.
   `GET /api/tests/status` keeps returning the template, so `command` contains `"--rootdir={root}"`.
2. **Failing-point label.** On the map the label of the failing point overlaps the node's own
   label and shows the test name. Show the failing **symbol's** name (last element of the failure
   path), offset below the node so the two labels never overlap.

## §1 Tracing plugin (supplied, do not edit)

`src/encomm_synapse/runner/synapse_trace.py` is a pytest plugin that uses Python 3.12's
`sys.monitoring` (`COVERAGE_ID`, `PY_START`, `DISABLE`, `restart_events()` per test) to record, for
every test node id, the `(co_filename, co_firstlineno)` of every Python function the test
executed. At the end it writes `{nodeid: [[filename, firstlineno], ...]}` to the path in the
environment variable `SYNAPSE_TRACE_OUT`. The reviewer ran it on `tests/fixtures/py_failing/`: it
records exactly the functions each test calls, including `<genexpr>`, and creates no file in the
target.

Use it like this (pytest adapter only):

- Before a run, copy it (read with `importlib.resources` or relative to `runner/__file__`) to
  `state_dir / "plugin" / "synapse_trace.py"` if missing or different.
- Tracing is on when the target's Python is 3.12 or newer. Find out once per `{python}` with
  `[python, "-c", "import sys; print(sys.version_info[0], sys.version_info[1])"]` and cache it.
- When tracing: environment `PYTHONPATH=<state>/plugin` (prepend to any existing value with
  `os.pathsep`), `SYNAPSE_TRACE_OUT=<state>/trace-<run_id>.json`, and add `-p synapse_trace` to
  the command right after `pytest`. Keep the trace file with the newest 5 runs, like the JUnit
  files.
- `RunSummary` gains `traced: bool` and `selection: list[str] | None`.

## §2 Coverage, test status and analysis

### Store (schema version 3, rebuild on mismatch as before)
- `test_coverage(test_id TEXT, node_id TEXT, PRIMARY KEY (test_id, node_id))`.
- `test_status(test_id TEXT PRIMARY KEY, status TEXT, run_id TEXT, finished_at TEXT)`.

### Ingesting a run
- **Pytest node id → graph test id**: drop a `[...]` parametrisation suffix, keep the first `::`,
  turn every further `::` into `.` (`tests/test_x.py::TestA::test_b` → `tests/test_x.py::TestA.test_b`).
- **Trace hit → node**: make the file relative to the target (drop hits outside it, POSIX
  separators); the node is the **innermost non-file node** of that file containing
  `firstlineno`; if none, the node of that file whose `start_line` is the smallest one in
  `[firstlineno, firstlineno + 10]` (decorators); otherwise drop the hit. Never record a test as
  covering itself.
- For every test in the trace, **replace** its `test_coverage` rows with the new set.
- For every JUnit case of the run, upsert `test_status` with its status (`passed`, `failed`,
  `error`, `skipped`), using the same test identity rules as S05.

### `src/encomm_synapse/analysis.py`
- **Test nodes**: `function`/`method` nodes whose `name` starts with `test` and whose file is
  `test_*.py`, `*_test.py`, or lies under a directory named `tests` or `test`.
- `select_tests(state_dir, changed: list[str]) -> Selection` (`test_ids: list[str]` sorted,
  `source: "coverage" | "static" | "mixed" | "none"`):
  - changed test nodes select themselves;
  - **coverage**: if a changed node is covered by at least one test in `test_coverage`, select
    every test covering it;
  - **static**: for changed nodes that no test covers, walk **callers** backwards over `calls`
    and `references` edges (breadth-first, at most 6 steps) and select every test node reached;
  - `source` is `coverage` if only the coverage rule selected tests, `static` if only the static
    rule did, `mixed` if both, `none` if nothing was selected. Changed test nodes count as
    `coverage` when coverage data exists, otherwise `static`.
- `suspects(state_dir, limit: int = 20) -> list[Suspect]` (`node_id`, `score`, `failed`,
  `passed`), the **Ochiai** score over non-test, non-file nodes:
  - `failed(n)` = tests with status `failed` or `error` that cover `n`; `passed(n)` = tests with
    status `passed` that cover `n`; `F` = all tests with status `failed` or `error`;
  - `score = failed(n) / sqrt(F * (failed(n) + passed(n)))`, 0 when `failed(n)` or `F` is 0;
    rounded to 6 decimals;
  - only `score > 0`, sorted by `-score` then `node_id`.

The reviewer verified these rules on `py_failing`: before any run, changing `average` selects
`test_average` statically; after one traced run the three non-test functions on the failing
chain score `0.57735` (1 failed, 2 passed each) and `average` scores 0.

## §3 Runs with a selection, auto-run

- `TestRunner.run(trigger="manual", run_id=None, selection: list[str] | None = None)`: for pytest,
  append the selected graph test ids converted back to pytest node ids (first `::` kept, further
  `.` inside the test part → `::`). If the joined selection is longer than 20 000 characters, pass
  the distinct test files instead. `test.run.started` gains `selection` (the list, or `null`) and
  `traced`.
- **Auto-run** (now on by default for projects with an adapter; `auto_run` in `tests.json` still
  switches it off): 2 s after the last `node.changed`, take its `added` and `modified` ids, call
  `select_tests`, and run only that selection with `trigger="auto"`. Nothing selected → no run. More
  than 300 selected → no run; append an event `test.selection.skipped`
  `{count, source, reason: "too many tests; run manually"}`.
- After every run append `suspicion.updated` with the top 20 suspects.
- New button **Map tests**: a full, traced run (no selection) with `trigger="map"`; it builds the
  coverage map. Coverage accumulates across runs, so partial runs also help.

## §4 API and UI

- `GET /api/suspects?limit=20` → `[{node_id, score, failed, passed}]`.
- `GET /api/view`: every node gains `suspicion` = the highest suspect score among its members
  (package: its files' symbols; file: its symbols; symbol: its own), `0.0` when none.
- `GET /api/tests/status` gains `coverage_tests` (tests with coverage rows) and
  `coverage_nodes` (distinct covered nodes).
- **Heat on the map**: a node with `suspicion > 0` gets a warm halo whose colour goes from amber
  (`#fbbf24`) to red (`#ef4444`) with the score and whose size grows with it; the legend gains
  `suspect heat`.
- **Suspects panel** (right side, below Failures, collapsible): top 10 rows with a score bar, the
  symbol, and `failed / passed` counts; clicking opens the `symbols` level of that file with the
  symbol selected.
- Header: **Map tests** button and a small `coverage N tests` counter; the pill shows
  `auto · N tests` while an auto run with a selection is active.
- React live to `suspicion.updated` and `test.selection.skipped` (show a short notice in the feed).

## §5 Tests

- `tests/test_acceptance_s06.py` (supplied) must pass unchanged. It runs real pytest with the
  plugin on `tests/fixtures/py_failing/`.
- `tests/test_analysis.py`: node id conversions both ways (class-based, parametrised); the
  decorator fallback of trace mapping; `mixed` source; the 6-step limit of the static walk;
  `test.selection.skipped` above 300; a target Python below 3.12 runs untraced (monkeypatch the
  version probe).
- `tests/test_server.py`: auto-run after `node.changed` runs only the selection (use the
  fixture and the live layer's callback; poll up to 30 s).

## §6 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §7 Manual check on the real repository (read-only)

1. Record `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short`.
2. Through SYNAPSE, run **one test file** of Kalhas with tracing (a configured command or a
   selection of that file's tests), e.g. `tests/test_colony_ui.py`. Report totals, duration with
   and without tracing (run it twice), the number of coverage rows written, and the top 5
   suspects (there may be none if everything passes).
3. Pick one function covered by that file and report what `select_tests` returns for it.
4. Repeat step 1: the output must be identical.

## §8 Report

Write `handoffs/S06/S06_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. The manual check (§7), including the tracing overhead.
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
