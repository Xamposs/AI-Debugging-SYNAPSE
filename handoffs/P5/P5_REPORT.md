# P5 report

Status: complete. The implementation, final gates, real-project measurement, temporary runtime exercise, and headless UI check are finished. The real project produced no HTTP edges, so it cannot supply the requested ten real-edge examples.

## Preflight

- Latest commit subject: `P4: triage, problems, timeline, agent gate`.
- `git status --short`: empty before P5 work.
- `uv run pytest`: `241 passed in 309.02s (0:05:09)`. `TEMP` and `TMP` were set to `C:\Users\xampos\synapse-p3-temp` because the default temporary directory was inaccessible.

## Section status

- §0: complete; preflight passed.
- §1: complete; configured static checkers run with state-directory output and caches, isolated build modes, shared test locking, diagnostic history, new/fixed events, Problems integration, Checks panel, agent gate, MCP and doctor integration. The initial full gate passed with `263 passed in 288.06s (0:04:48)`; subsequent integration fixes are covered by the final gate.
- §2: complete; indexed HTTP routes and calls produce matched edges and unmatched lists, participate in graph traversal and test selection, and appear in the map and symbol details. The §2 gate passed with `274 passed in 291.59s (0:04:51)` before the later matcher corrections; those corrections are covered by the final gate.
- §3: complete; configured log following, command capture, mapped and grouped runtime errors, repeat throttling, runtime Problems, diagnosis evidence, agent output and project settings are implemented.
- §4: complete; fake-tool, parser, unchanged-target, detection, diagnostic diff, HTTP framework and matching, runtime, CLI and MCP tests are included. Protected acceptance tests were not edited.
- §5: complete; final gate output is below.
- §6: complete with the data limitation above; measurements and runtime evidence are below.
- §7: complete; this report is written and printed.

## Files

- Modified: `src/encomm_synapse/{analysis,check,cli,doctor,mcp_server,model,problems,store,triage}.py`; `diagnosis/{consensus,context,verify}.py`; `graph/indexer.py`; `live/watcher.py`; `server/{app,hub,tests}.py`; `view/aggregate.py`; and `web/{app.js,index.html,styles.css}`.
- Added: `src/encomm_synapse/checks/{__init__,parsers,runner,service}.py`, `src/encomm_synapse/graph/http_links.py`, `src/encomm_synapse/live/runtime.py`, `tests/data/fake_checker.py`, and `tests/{test_checks,test_http_links,test_runtime}.py`.
- Report: [P5_REPORT.md](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P5/P5_REPORT.md>).

## Final gates

- `uv run pytest`: `303 passed in 305.12s (0:05:05)`.
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `106 files already formatted`
- `uv run mypy src tests`: `Success: no issues found in 103 source files`
- `node --check src/encomm_synapse/web/app.js` and `git diff --check`: passed.

## Manual check

`Encomm-Kalhas` had existing changes before the exercise. Its `git status --short` output was identical before and after. The state and checker caches were outside the repository; Git optional locks were disabled for the status checks.

- `synapse doctor`: Ruff found; mypy found; exit code **0**.
- Index: 482 files and 11,719 nodes, taking 11.376 seconds. HTTP edges: **0**; unmatched routes: **69**; unmatched calls: **0**. There are no real HTTP edges from which to list ten examples. The observed JavaScript calls use variables such as `fetch(path, options)` rather than the literal URL forms covered by this slice.
- One static-check pass: Ruff **1 error, 0 warnings** in 0.250 seconds; mypy **41 errors, 0 warnings** in 16.125 seconds. Total elapsed time: **16.516 seconds**. Both checkers completed.
- A temporary copy of `tests/fixtures/py_failing` ran `calc.api.total([1, -2])` four times using `synapse run`; exit code **0**. It recorded four occurrences and one `runtime.error` event, with no repeat event during the short run. This demonstrates throttling within the one-minute interval.

The initial event, showing its identifying fields and mapped frames (the stored event also contains the trace and log excerpt):

```json
{
  "seq": 2,
  "ts": "2026-11-16T13:25:29.158537+00:00",
  "type": "runtime.error",
  "payload": {
    "signature": "4fd55f5c03dd65ff897ed373",
    "exception_type": "ValueError",
    "message": "negative value: -2",
    "frames": [
      {
        "path": "calc/api.py",
        "line": 5,
        "node_id": "calc/api.py::total"
      },
      {
        "path": "calc/core.py",
        "line": 8,
        "node_id": "calc/core.py::add_all"
      },
      {
        "path": "calc/core.py",
        "line": 8,
        "node_id": "calc/core.py::add_all"
      },
      {
        "path": "calc/core.py",
        "line": 3,
        "node_id": "calc/core.py::checked"
      }
    ],
    "occurrences": 1
  }
}
```

Its runtime problem, showing the identifying fields and count:

```json
{
  "id": "5cf7b2bf5e43877a",
  "kind": "runtime",
  "root_node": "calc/core.py::checked",
  "occurrences": 4,
  "first_seen": "2026-11-16T13:25:29.158537+00:00",
  "last_seen": "2026-11-16T13:25:29.490428+00:00",
  "culprit_change": null,
  "severity": 3.0
}
```

No culprit change was present because the temporary fixture was not edited before the runtime error. The complete event, trace, excerpt, problem, checker results and index measurements are in [results.json](<C:/Users/xampos/synapse-p5-final-d3dc8256/results.json>).

A separate headless Playwright exercise on a temporary synthetic project verified the Checks panel, runtime settings dialog, static and runtime problem cards, HTTP and runtime legends, and one HTTP edge. It reported no page errors. Its result is in [browser-result.json](<C:/Users/xampos/synapse-p5-browser-0183725f/browser-result.json>).

## Choices and what did not work

- HTTP extraction uses regular expressions constrained to the exact indexed call-reference positions, plus framework annotations. Only literal URLs, template parameters and literal-prefix concatenations are resolved; arbitrary URL variables are left unmatched. Matching keeps ambiguous candidates with divided confidence.
- Checker commands run offline where toolchains support it. Build tools use the shadow or out-of-source directory, and unavailable or incomplete checkers make the agent check `unknown` unless a new static error already makes it `broken`. Ruff findings are treated as errors because its JSON format does not provide an error/warning severity.
- Runtime excerpts retain up to 20 preceding and 20 following lines; a trace is emitted after 20 following lines or a short idle interval. A runtime patch with no previously failing test remains `unverified` even when reaching tests pass.
- The first real-project pass exposed a false unmatched call inside a quoted string. The matcher was corrected to require the indexed identifier's exact byte position, and the repeated measurement reported zero unmatched calls. Informational checker messages were also excluded from error problems, and an Axios template-literal case was added.
- Testing exposed a concurrent SQLite initialization race and an automatic-test retry race around the shared checker lock. Both were corrected and covered by tests. The first browser probe checked the dialog before its asynchronous settings request completed; waiting for the dialog resolved that test-timing issue.
