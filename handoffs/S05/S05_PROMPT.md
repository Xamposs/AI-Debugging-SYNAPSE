# S05 — run the target's tests and draw the failure path on the map

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (D1, D5, D6) and the
existing code (`server/app.py`, `server/hub.py`, `web/app.js`, `store.py`, `live/watcher.py`).

**Goal of this slice:** SYNAPSE runs the tests of the project it observes, outside the agent, and
when a test fails it shows *where*: the chain of functions from the test to the line that broke,
drawn in red on the map.

**In scope:** a security fix (§0A), the `runner` package (JUnit parsing, stack frames, adapters,
runs), the tests API, events, and the failures UI on the map.

**Out of scope, do not start:** per-test coverage, suspiciousness heat, affected-test
selection, MCP.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s0*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `handoffs/**` (except your report).
- No new dependencies. No external JS library.
- **The target stays read-only.** Every test run must leave the target folder byte-identical:
  no `__pycache__`, no `.pytest_cache`, no reports inside it. JUnit files and logs go to the
  state directory. The acceptance test checks this with a snapshot.
- `subprocess` with argument lists only, never `shell=True`.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S04: projects hub; S05 inputs`.
2. `git status --short` → empty.
3. `uv run pytest tests/test_acceptance_s05.py` fails only with
   `ModuleNotFoundError: No module named 'encomm_synapse.runner'`.

## §0A Security fix from the S04 review (do this first)

The reviewer confirmed **Cross-Site WebSocket Hijacking**: any web page open in the owner's
browser can connect to `ws://127.0.0.1:8765/.../ws` and read the live event stream (file paths,
symbol names, changes) of his private projects, because the HTTP middleware does not run for
WebSockets. The single-project server (`synapse serve`) also has no `Host` check, so it is open
to DNS rebinding.

Create `src/encomm_synapse/server/security.py` with the shared rules and use it in both servers:

- `create_app(root, state_dir, live=None, allowed_hosts: list[str] | None = None)`. When
  `allowed_hosts` is not `None`:
  - `TrustedHostMiddleware(allowed_hosts=...)`;
  - a `POST`/`PUT`/`PATCH`/`DELETE` whose `Origin` header is present and whose
    `urlsplit(origin).netloc` is not equal (case-insensitive) to the request's `Host` header →
    **403**. This is a strict same-origin check: `http://127.0.0.1:9999` is refused by a server
    on port 8765;
  - the WebSocket endpoint applies the same rule **before `accept()`**: a present `Origin`
    whose netloc differs from `Host`, or whose hostname is not allowed, is closed with code
    1008. A missing `Origin` (non-browser clients) is allowed.
  When `allowed_hosts` is `None` (library default, used by older tests) nothing changes.
- `synapse serve` passes `["127.0.0.1", "localhost"]`.
- The hub switches to the same strict same-origin rule for its own unsafe methods, and passes
  its `allowed_hosts` to every mounted `create_app(...)`, so `/p/<id>/ws` is protected too.

## §1 Runner package (`src/encomm_synapse/runner/`)

### `frames.py`
`Frame(NamedTuple)`: `path: str`, `line: int`. `extract_frames(text) -> list[Frame]` in order
of appearance:
- Python native traceback lines: `File "<path>", line <n>` → `Frame(path, n)`;
- generic `path:line` references (pytest long format, JS/TS stacks, Go, Rust …): a path that
  starts at the beginning of a line, after whitespace or after `(`, optionally with a drive
  letter (`C:`), without spaces, ending in one of
  `py pyi js jsx mjs cjs ts tsx go rs java kt cs rb php c cc cpp h hpp`, followed by
  `:<line>` (anything after the line number, e.g. `:10` or `: in total`, is ignored);
- a position already matched by the native-traceback rule is not matched twice.
The reviewer's reference implementation is two regular expressions; the acceptance test pins the
behaviour on pytest, JavaScript and native tracebacks.

### `junit.py`
`CaseResult` (frozen): `classname`, `name`, `status` (`passed | failed | error | skipped`),
`message: str | None`, `text: str` (the element text, `""` if none), `time_s: float`.
`parse_junit(path) -> list[CaseResult]` over every `<testcase>` in document order (nested
`<testsuites>`/`<testsuite>` included); status from the first child among `failure`, `error`,
`skipped`, else `passed`. Use `xml.etree.ElementTree`.

### Adapters and configuration
Per-project configuration in `state_dir / "tests.json"`:
`{"command": list[str] | null, "auto_run": false, "timeout_s": 1200}` (defaults when missing).
The command may use the placeholders `{junit}` (path of the JUnit file to write) and `{python}`.
When `command` is null the adapter is detected:
- **pytest**, if the target has any of `pyproject.toml`, `pytest.ini`, `setup.cfg`, `tox.ini`,
  `conftest.py`, or a `tests/` or `test/` directory containing `test_*.py`. Command:
  `[{python}, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--junitxml={junit}"]`, where
  `{python}` is the target's own `.venv\Scripts\python.exe` or `.venv/bin/python` if it exists,
  otherwise `sys.executable`. Environment adds `PYTHONDONTWRITEBYTECODE=1`.
- **vitest**, if `package.json` lists `vitest` in `dependencies` or `devDependencies` and `npx`
  is found with `shutil.which`: `[npx, "vitest", "run", "--reporter=junit", "--outputFile={junit}"]`.
- Otherwise there is no adapter; runs are refused with a clear message ("no test runner
  detected; set a command"). A configured command is reported as adapter `custom`.

### `run.py`
`TestRunner(root, state_dir)` (set `__test__ = False` so pytest does not collect it) with
`run(trigger: str = "manual", run_id: str | None = None) -> RunSummary`
(`run_id`, `adapter`, `exit_code`, `duration_ms`, `totals`, `failures`, `error`).
- Run with `cwd=root`, the configured timeout, stdout and stderr captured to
  `state_dir / f"test-{run_id}.log"`; JUnit written to `state_dir / f"junit-{run_id}.xml"`.
  Keep only the newest 5 runs' JUnit and log files.
- `totals` = `{"tests", "passed", "failed", "errors", "skipped"}` from the JUnit cases. If no
  JUnit file was produced or the timeout fired, totals are zeros and `error` explains why.
- **Test identity.** For each case, try the files obtained from `classname` (if it contains `/`,
  use it as a path; otherwise drop trailing dotted segments one at a time and test
  `segments joined by "/"` + `.py`) until one is a file node in the store. Then the test id is
  `<file>::<name>` or `<file>::<Class>.<name>` if such a node exists (strip a `[...]`
  parametrisation suffix for the lookup); otherwise `<classname>::<name>`.
- **Failure path** (failed and error cases only): frames from `extract_frames(text)`; make
  absolute paths inside the target relative to it (POSIX), drop frames outside the target,
  turn `\` into `/`; map each frame to the **innermost non-file node** of that file whose line
  range contains the line; drop unmapped frames; collapse consecutive duplicates. Then, if the
  test's own node exists and the path does not start with it: reverse the path if it *ends* with
  it (JavaScript stacks are innermost-first), otherwise prepend it.
- Events, in this order: `test.run.started` `{run_id, trigger, adapter, command}`; one
  `test.result` per failed or errored case `{run_id, test_id, classname, name, status, message,
  frames: [{path, line}], failure_path}`; `test.run.finished`
  `{run_id, trigger, adapter, exit_code, duration_ms, totals, error}`. Passing cases produce no
  event (they are counted in `totals`).

## §2 Tests API (in `create_app`, therefore also under `/p/<id>/` in the hub)

- `POST /api/tests/run` → **202** `{run_id}` and the run starts in a background thread; **409**
  if a run of this project is already active; **400** if there is no adapter.
- `GET /api/tests/status` → `{running, run_id, adapter, command, auto_run, last_run}`, where
  `last_run` is built from the newest `test.run.finished` event (so it survives restarts) or
  `null`.
- `GET /api/tests/results?run_id=` → the `test.result` payloads of that run (default: the last
  finished run).
- `PUT /api/tests/config` with `{command: list[str] | null, auto_run: bool}` → saves
  `tests.json`, returns the new status.
- **Auto-run**: when `auto_run` is true and the project's watcher appends a `node.changed`,
  start a run with `trigger="auto"` 2 s after the last change, unless one is active (then run
  once more after it). Default is off; affected-test selection comes in S06.

## §3 Map UI

- **Header**: a test status pill (`tests · running…` amber pulse, `✓ N passed` green,
  `✗ N failed` red, `no runner` grey), a **Run tests** button and an **auto** toggle.
- **Stats row**: add `failing N` (red when N > 0).
- **Failures panel** (right side, below the live feed, collapsible): one row per failure of the
  last run: test label (`name`), the first line of `message` in red, the last element of the
  failure path in monospace. Clicking a row selects that failure.
- **Failure path on the map**: map every id of the selected failure's `failure_path` to the
  member of the current view that contains it (same mapping as live signals). Draw red
  (`#f87171`) Bézier segments between consecutive distinct members, even when no regular link
  exists, with red dots flowing from the test toward the failing point; red rings on those
  members, and a stronger pulsing ring plus a label on the last one (the failing point). A
  double click on a row opens the `symbols` level of the failing point's file with that symbol
  selected.
- Members touched by any failure of the last run keep a light red tint until a run passes;
  the legend line `failure path` shows the number of failures.
- **Live**: react to `test.run.started`, `test.result` and `test.run.finished` over the
  WebSocket (pill, panel and map update without reloading).

## §4 Tests

- `tests/test_acceptance_s05.py` (supplied) must pass unchanged. It runs the real pytest on the
  supplied fixture `tests/fixtures/py_failing/`, so it takes a few seconds.
- `tests/test_runner.py`: adapter detection (pytest by `conftest.py`, vitest by `package.json`
  only when `npx` is found — monkeypatch `shutil.which`, none for an empty folder); configured
  command with `{junit}` and `{python}`; a runner that produces no JUnit file gives zero totals
  and an `error`; only the newest 5 runs' files are kept; the test identity rules (dotted
  classname, class-based test, parametrised name, JavaScript path classname).
- `tests/test_security.py`: `synapse serve`'s app factory uses the allowed hosts; a POST with
  `Origin: http://localhost:8765` to a server addressed as `127.0.0.1:8765` is refused (strict
  same-origin).
- `tests/test_server.py`: 409 for a second run while one is active (use a slow configured
  command, e.g. `[{python}, "-c", "import time; time.sleep(3)"]`), 400 without an adapter,
  `PUT /api/tests/config` round trip.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Manual check on the real repository (read-only)

1. `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short` → record the output.
2. Run its tests once through SYNAPSE (for example
   `uv run python -c "...TestRunner(root, default_state_dir(root)).run()..."`), timeout 20 min.
3. Record adapter, command, totals, duration and the number of failures with a non-empty
   failure path.
4. Run step 1 again: the output must be identical. Report both.

## §7 Report

Write `handoffs/S05/S05_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. The manual check (§6).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
