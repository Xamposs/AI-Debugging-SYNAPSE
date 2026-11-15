# S07 report

STATUS: COMPLETE

## Preflight

- `git log -1 --format=%s`: `S06: tracing, affected tests, suspect heat; S07 inputs`.
- The working tree was not empty on arrival: `src/encomm_synapse/analysis.py`,
  `src/encomm_synapse/cli.py`, `src/encomm_synapse/runner/run.py`,
  `src/encomm_synapse/server/tests.py`, and `src/encomm_synapse/store.py` were modified;
  `src/encomm_synapse/mcp_server.py` was untracked. These existing changes were preserved
  and developed further.
- The original `uv run pytest tests/test_acceptance_s07.py` produced three setup errors:
  access was denied to `C:\Users\xampos\AppData\Local\Temp\pytest-of-xampos`.
  It did not fail with the expected missing-module error: `mcp_server.py` already existed.
  With `TEMP` and `TMP` set to a separate writable directory, the unchanged acceptance
  file passed: `3 passed in 5.73s`.

## Files created or changed

- `README.md`
- `src/encomm_synapse/analysis.py`
- `src/encomm_synapse/cli.py`
- `src/encomm_synapse/mcp_server.py` (already untracked on arrival)
- `src/encomm_synapse/runner/run.py`
- `src/encomm_synapse/server/tests.py`
- `src/encomm_synapse/store.py`
- `src/encomm_synapse/web/app.js`
- `src/encomm_synapse/web/index.html`
- `tests/test_mcp.py` (new)
- `tests/test_runner.py`
- `tests/test_server.py`
- `handoffs/S07/S07_REPORT.md` (this report)

## Gates

Final command outputs, last line of each. For pytest, `TEMP` and `TMP` pointed to
`C:\Users\xampos\synapse-s07-temp` because the default pytest temp directory was inaccessible.

```text
uv run pytest: 111 passed in 42.51s
uv run ruff check .: All checks passed!
uv run ruff format --check .: 51 files already formatted
uv run mypy src tests: Success: no issues found in 48 source files
```

## Manual check: Encomm-Kalhas

`git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short` returned the following
identical output before and after the MCP session:

```text
 M .github/workflows/reexecute.yml
 M kalhas/colony_ui/app.js
 M kalhas/colony_ui/index.html
 M kalhas/colony_ui/styles.css
 M scripts/pan_attribution_tasks.py
 M scripts/pan_calibration_tasks.py
 M scripts/pan_trend_tasks.py
 M scripts/verify_dataset_bundles.py
 M tests/test_colony_ui.py
 M tests/test_reexecution_scope.py
?? "Claude outputs/"
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-2026-11-12.md
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-new.md
?? docs/reviews/
?? handoffs/
?? output/
?? scripts/pan_validation_tasks.py
?? scripts/run_pan_validation.py
?? tests/test_pan_validation_scripts.py
```

A stdio client started `uv run synapse mcp` on that repository. Indexing reported 479 files.
The tool list was: `synapse_status`, `synapse_failures`, `synapse_suspects`, `synapse_node`,
`synapse_callers`, `synapse_callees`, `synapse_recent_changes`, `synapse_affected_tests`,
and `synapse_run_tests`.

`synapse_status` returned project `Encomm-Kalhas`, root
`C:\Users\xampos\Desktop\Encomm-Kalhas`, 479 files, 11194 symbols, 0 failing,
0 known tests, 0 coverage tests, 0 coverage nodes, `last_run: null`, and
`indexed_at: 2026-11-15T10:38:53.929775+00:00`.

`synapse_node` for `kalhas/application/hashing.py::canonical_json` returned a Python
function at `kalhas/application/hashing.py:12-14`, with this snippet:

```python
def canonical_json(payload: object) -> str:
    """Render payload as canonical JSON: sorted keys, no insignificant whitespace."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
```

Its callers list had 188 entries, first five:

```text
kalhas/application/adaptive_condition_evaluator.py::_verify_condition_authority
kalhas/application/adaptive_condition_evaluator.py::_verify_event_agreement
kalhas/application/adaptive_policy_identity.py::adaptive_policy_content_hash
kalhas/application/adaptive_policy_identity.py::adaptive_policy_identifier
kalhas/application/adaptive_run_planner.py::adaptive_run_input_hash
```

Its callees list was empty. `synapse_callers` for the same node at depth 2 returned
969 entries, first five:

```text
kalhas/api/routes.py::replay_run_route
kalhas/api/routes_realization.py::_verified_realization_replay_manifest
kalhas/application/adaptive_action_trajectory_runtime.py::_build_result
kalhas/application/adaptive_action_trajectory_runtime.py::_evaluate
kalhas/application/adaptive_action_trajectory_runtime.py::_preflight
```

## Choices and limitations

- Current known-test counts exclude statuses whose test file is no longer a graph file,
  just as current failures do. Deleted-file statuses are also excluded from suspect scores.
- A small SQLite database in the state directory serializes lock-file creation, stale
  replacement and release. The actual run lock remains the exclusively created
  `tests.lock`; this prevents concurrent stale-lock claimants from replacing one another.
- An empty MCP test selection returns an error instead of silently running the full suite.
  A nonempty selection with a non-pytest adapter also returns an error: those adapters do
  not implement selective execution. Omit the selection to request a full run.
- Negative suspect limits and lookback minutes, and depths below one, return caller errors;
  a zero suspect limit returns an empty list.
- The UI uses current failure details throughout and keeps the last run as separate text.
  No interactive browser inspection was performed; the API and stdio behavior were tested.

## What did not work

The original default pytest temporary directory was inaccessible, so preflight did not
meet the prompt's expected clean baseline. Using a separate writable temporary directory
allowed the unchanged acceptance tests and the final full suite to pass. The worktree was
already dirty at preflight, as listed above.
