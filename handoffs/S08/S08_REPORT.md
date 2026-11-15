# S08 report

STATUS: COMPLETE

## Preflight

- `git log -1 --format=%s`: `S07: MCP server, current failure state, run lock; S08 inputs`.
- `git status --short`: empty.
- With the default temporary directory, the preflight pytest commands encountered
  `PermissionError: [WinError 5] Access is denied` under
  `C:\Users\xampos\AppData\Local\Temp\pytest-of-xampos`.
- With `TEMP` and `TMP` set to the writable `C:\Users\xampos\synapse-s07-temp`,
  `tests/test_acceptance_s01.py` had the expected `1 failed, 3 passed` (only
  `test_python_graph_is_exact` failed), and `tests/test_acceptance_s08.py` had the
  expected `4 failed`. Both supplied acceptance files passed unchanged after implementation.

## Files created or changed

- `src/encomm_synapse/graph/indexer.py`
- `src/encomm_synapse/graph/languages.py`
- `src/encomm_synapse/graph/python_resolve.py` (new)
- `src/encomm_synapse/model.py`
- `src/encomm_synapse/store.py`
- `src/encomm_synapse/web/app.js`
- `tests/test_python_resolve.py` (new)
- `handoffs/S08/S08_REPORT.md` (this report)

## Gates

Last line of each final command; pytest used the writable `TEMP` and `TMP` above.

```text
uv run pytest: 120 passed in 44.89s
uv run ruff check .: All checks passed!
uv run ruff format --check .: 54 files already formatted
uv run mypy src tests: Success: no issues found in 51 source files
```

## Manual check: Encomm-Kalhas

The final cold index used `C:\Users\xampos\synapse-s08-manual-final-20261115` as a
separate state directory, leaving the existing project state untouched. It reported:

```text
files: 480
nodes: 11694
edges: 33895
unresolved_refs: 12252
builtin_refs: 10608
external_refs: 7171
duration_ms: 8524
edges at confidence 0.6: 2594
edges at confidence 0.9: 11949
edges at confidence 0.95: 8138
edges at confidence 1.0: 11214
```

The prompt's earlier reports give approximately 31,000 unresolved references as the
before figure. The final `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short`
was identical immediately before and after this index:

```text
 M kalhas/colony_ui/app.js
 M kalhas/colony_ui/index.html
 M kalhas/colony_ui/styles.css
 M tests/gate29_1_helpers.py
 M tests/test_colony_ui.py
?? "Claude outputs/"
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-2026-11-12.md
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-new.md
?? docs/reviews/
?? handoffs/
?? output/
?? tests/test_mechanism_realization_runtime_pan.py
```

An earlier status captured at preflight did not include `tests/gate29_1_helpers.py` or
`tests/test_mechanism_realization_runtime_pan.py`; these appeared during the first manual
check. The final check above was repeated with matching immediate before/after status.

## Choices and limitations

- Persisted imports retain their original module spelling and form as well as their resolved
  kind and module file. Resolution is refreshed on every pass so adding or deleting a module
  can change a binding without reparsing its importing file.
- An ambiguous module suffix is treated as unresolved rather than external. For a relative
  module where both a `.py` file and a package `__init__.py` exist, the `.py` file is chosen.
- If a file binds the same alias multiple times, the last import found in source order wins;
  imports inside functions participate in the same per-file binding table.
- Schema version 5 uses the existing rebuild-on-mismatch behavior. As with prior schema
  rebuilds, an older per-target cache, including its stored events and test state, is rebuilt.
- No interactive browser inspection was performed; the summary counters and graph behavior
  were verified in the automated tests.

## What did not work

The default pytest temporary directory was inaccessible, so the preflight and final pytest
run used a separate writable temporary directory. Kalhas's status changed between the early
preflight snapshot and the first manual check; the final manual check had matching immediate
before/after status, as shown above.
