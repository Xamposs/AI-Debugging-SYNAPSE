# S05 — runner, tests API, failures UI: report

## 1. STATUS: COMPLETE

## 2. Preflight (read-only, before any change)

| Check | Command | Result |
| --- | --- | --- |
| Last commit subject | `git log -1 --format=%s` | `S04: projects hub; S05 inputs` |
| Working tree | `git status --short` | empty |
| Acceptance contract | `uv run pytest tests/test_acceptance_s05.py` | collection error, only `ModuleNotFoundError: No module named 'encomm_synapse.runner'` |

## 3. Files created or changed

Created:

- `src/encomm_synapse/server/security.py` — shared host/origin rules: `origin_refused`, `install_http_guard` (TrustedHost plus the strict same-origin 403 for POST/PUT/PATCH/DELETE), `guard_websocket` (checks before `accept()`, closes 1008).
- `src/encomm_synapse/runner/__init__.py`
- `src/encomm_synapse/runner/frames.py` — `Frame`, `extract_frames` (native `File "...", line N` plus generic `path:line`, ordered, no double match).
- `src/encomm_synapse/runner/junit.py` — `CaseResult`, `parse_junit` over every `<testcase>` in document order.
- `src/encomm_synapse/runner/adapters.py` — `TestConfig`, `load_config`/`save_config`, `python_for`, pytest/vitest detection, `Adapter.resolve`.
- `src/encomm_synapse/runner/run.py` — `TestRunner`, `RunSummary`, JUnit totals, test identity, failure path mapping, run pruning, process-tree timeout kill.
- `src/encomm_synapse/server/tests.py` — `TestService`, the four endpoints, auto-run debounce.
- `tests/test_runner.py` (8 tests), `tests/test_security.py` (2 tests).

Changed:

- `src/encomm_synapse/cli.py` — `synapse serve` passes `allowed_hosts=["127.0.0.1", "localhost"]`.
- `src/encomm_synapse/server/app.py` — `create_app(..., allowed_hosts=None)`, HTTP guard, WebSocket guard, `TestService` on `app.state`, tests API mounted, watcher callback forwarded to the service.
- `src/encomm_synapse/server/hub.py` — shared `origin_refused` for unsafe methods (with `Host`), `allowed_hosts` passed to every mounted `create_app`, test services tracked/stopped on removal, mounted live watcher notifies its service.
- `src/encomm_synapse/web/index.html`, `web/styles.css`, `web/app.js` — test pill, Run tests, auto toggle, `failing N`, collapsible Failures panel, red failure path (Bézier, flowing dots, rings, pulsing label, tint), legend `failure path`, live event handling, double-click to the symbols level.
- `tests/test_server.py` — 409 while active, 400 without an adapter, config round trip (plus the existing tests).

Untouched as required: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `docs/**`, `tests/test_acceptance_s05.py`, `tests/fixtures/**`, `web/vendor/**`, other handoffs.

## 4. Gates (last line of each command)

```text
uv run pytest                      -> 90 passed in 21.58s
uv run ruff check .                -> All checks passed!
uv run ruff format --check .       -> 44 files already formatted
uv run mypy src tests              -> Success: no issues found in 41 source files
```

The four gate commands were run with `TEMP`/`TMP` set to `C:\Users\xampos\AppData\Local\Temp\opencode`; see §7 for why. The four S05 test files alone: 29 passed (`test_runner.py`, `test_security.py`, `test_server.py`, `tests/test_acceptance_s05.py`).

## 5. Manual check on the real repository (§6)

Target: `C:\Users\xampos\Desktop\Encomm-Kalhas`, state `C:\Users\xampos\AppData\Local\synapse\718ad7ddcda619f7`, index `475 files / 11683 nodes / 32997 edges`.

### Step 1 — before

`git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short`:

```text
 M kalhas/colony_ui/app.js
 M kalhas/colony_ui/index.html
 M kalhas/colony_ui/styles.css
 M tests/test_colony_ui.py
?? "Claude outputs/"
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-2026-11-12.md
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-new.md
?? docs/reviews/
?? handoffs/
?? output/
```

`status --short --ignored` added the pre-existing ignored entries (`.mypy_cache/`, `.pytest_cache/`, `.ruff_cache/`, `.venv/`, the two handoff markdown files, `kalhas/__pycache__/` and the other pre-existing `__pycache__/` dirs, `tests/fixtures/`). Both captures are stored byte-for-byte in `C:\Users\xampos\AppData\Local\Temp\opencode\kalhas-before*.txt`.

### Step 2 — run through SYNAPSE

`TestRunner(root, default_state_dir(root)).run()`, detected adapter `pytest`, timeout 1200 s:

```text
run_id       4a538cbd74f74a62
adapter      pytest
command      C:\Users\xampos\Desktop\Encomm-Kalhas\.venv\Scripts\python.exe -m pytest
             -p no:cacheprovider -q --junitxml=<state>\junit-4a538cbd74f74a62.xml
exit_code    null
duration_ms  1200046            (20 min, the configured timeout)
totals       tests 0, passed 0, failed 0, errors 0, skipped 0
error        test run timed out after 1200s
failures     0, failures with non-empty path 0
```

The suite has 213 test files / 8911 collected tests and could not finish in the 20-minute budget, so no real failure path came out of this run; totals are zeros because the timeout fired (per the prompt). The timed-out run is logged to `test-4a538cbd74f74a62.log` in the state directory.

The timed-out pytest left orphaned `verify_dataset_bundles.py` processes; they were stopped with `Stop-Process` and the timeout path was then changed to kill the whole process tree (`taskkill /F /T /PID` on Windows, `killpg` elsewhere) — covered by `test_a_timeout_stops_the_run_and_reports_an_error`.

### Step 3 — targeted real-repo run (additional evidence)

To exercise a completed real run (and because the full suite cannot finish in budget), the same target was run once with a configured command over one file, `tests/test_colony_ui.py` (30 tests, in-process `TestClient`, no writes):

```text
run_id        d0da758516ff4fcc
adapter       custom
command       .venv\Scripts\python.exe -m pytest -p no:cacheprovider -q
              tests/test_colony_ui.py --junitxml=<state>\junit-d0da758516ff4fcc.xml
exit_code     0
duration_ms   3012
totals        tests 30, passed 30, failed 0, errors 0, skipped 0
error         null
failures      0, failures with non-empty path 0
```

`tests.json` was deleted afterwards so the project is back on adapter auto-detection (verified: `detect_adapter` still returns the pytest command above). `junit-d0da758516ff4fcc.xml` and `test-d0da758516ff4fcc.log` stay in the state directory.

Failure-path behaviour was verified end to end on `tests/fixtures/py_failing/` instead: the acceptance test asserts the mapped path, and the browser check at `http://127.0.0.1:8799/` (temporary state dir) showed pill `✗ 1 FAILED`, one failure row, the red path with flowing dots, no console errors, and a double click opening `calc/core.py::checked` at the `symbols` level.

### Step 4 — after

Both `git status --short` and `git status --short --ignored` are byte-identical to step 1 (`kalhas-after.txt` vs `kalhas-before.txt`, `kalhas-after-ignored.txt` vs `kalhas-before-ignored.txt`). A recursive scan of the target for files modified during the runs (last 10 minutes) returned nothing. No `__pycache__`, `.pytest_cache` or report was created in the target; JUnit and logs are in the state directory.

## 6. Choices where the prompt was silent or ambiguous

1. **`PUT /api/tests/config` fields are optional.** Omitting `command` keeps the stored command; an explicit `null` clears it (so the adapter is re-detected). Omitting `auto_run` keeps the stored value. The UI omits `command` when it only toggles auto.
2. **`GET /api/tests/status.command`** returns the resolved adapter command, i.e. the template with `{python}`/`{junit}` still in place, and `null` when there is no adapter.
3. **Test id fallback** is `<classname>::<name>` with the raw JUnit `name` (parametrisation included); only the node lookup strips `[...]`. When the file is found, the id is `<file>::<name>` or `<file>::<Class>.<name>`.
4. **Frames outside the target and frames that would escape it** (absolute paths not under the root, relative paths containing `..`) are dropped from `frames` as well as from the path.
5. **A timed-out run reports zero totals** even if a partial JUnit file exists — the prompt says totals are zeros when "the timeout fired".
6. **`TestRunner.run()` with no adapter does not raise**: it returns a `RunSummary` with `adapter=None`, zero totals and `error="no test runner detected; set a command"`; the HTTP layer raises the 400 before a thread is started.
7. **`PYTHONDONTWRITEBYTECODE=1` is set for every adapter**, not just pytest, as extra protection for the read-only rule.
8. **Auto-run**: a 2 s `threading.Timer` is restarted on every `node.changed`; if a run is active when it fires, one more run is queued and started when the current one finishes. `auto_run` is re-read from `tests.json` before firing.
9. **Pruning** keeps the newest 5 run ids by modification time and removes both `junit-<id>.xml` and `test-<id>.log` per id.
10. **Hub**: mounting passes the hub's `allowed_hosts` to each `create_app`, so `/p/<id>/ws` is guarded; the hub's own unsafe-method check compares Origin netloc with `Host` and additionally requires the hostname to be allowed. A missing `Origin` stays allowed for non-browser clients.
11. **WebSocket refusal** closes with code `1008` before `accept()`; the endpoint returns immediately.
12. **Generic frame regex** only matches paths that start at the beginning of a line, after whitespace or `(`, so paths containing spaces are not matched (the reviewer's two-regex shape).
13. **An adapter-less run writes no events**: `TestRunner.run()` returns before the process starts, so only a run that resolved an adapter appends `test.run.started`, `test.result` and `test.run.finished`.

## 7. What did not work and why

- **Plain `uv run pytest` cannot run in this environment.** It fails with `PermissionError: [WinError 5] Access is denied: 'C:\Users\xampos\AppData\Local\Temp\pytest-of-xampos'` for every test that needs `tmp_path`, including tests untouched by this slice (e.g. `tests/test_store_schema.py`, `tests/test_view.py`). The stale directory `C:\Users\xampos\AppData\Local\Temp\pytest-of-xampos` exists but denies access to this user; it cannot be removed or re-permissioned without elevation. All gate runs therefore used `TEMP`/`TMP` = `C:\Users\xampos\AppData\Local\Temp\opencode`. Same for the manual run's state and output files. This is an environment problem, not a code problem: with the override the full suite is `90 passed`.
- **The real repository's full suite does not finish in the 20-minute budget** (8911 tests): the run times out, reports zeros plus `test run timed out after 1200s`, and the read-only check still passes. A targeted 30-test run on the same repository completed (exit 0, 3.0 s) and also left the target untouched.
- **The timed-out run initially left orphan processes** (`verify_dataset_bundles.py`). They were killed, and `run.py` now kills the whole process tree on timeout so the next timeout cannot leave orphans.
- **Fixture test id in the browser check** showed `tests.fixtures.py_failing.tests.test_calc::...` rather than `calc/core.py::checked`, because pytest's rootdir for the nested fixture is the outer SYNAPSE repo and the `classname` therefore does not resolve to a file node; the failure path itself was correct. This is the documented fallback and does not affect a target repository whose rootdir is its own root.
