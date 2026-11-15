# S06 report — test tracing, affected-test selection and suspect heat

1. `STATUS: COMPLETE`

## 2. Preflight

- `git log -1 --format=%s` → `S05: test runs, failure paths, websocket origin guard; S06 inputs`.
- `git status --short` → empty (clean working tree before S06).
- `Get-FileHash src/encomm_synapse/runner/synapse_trace.py -Algorithm SHA256` →
  `F32FAA1881B024414ED542407D44F40A2FA9F0403ED28F88312F96A2C9C02BCE` (matches the supplied plugin).
- `uv run pytest tests/test_acceptance_s06.py` failed exactly as expected before the work:
  `ModuleNotFoundError: No module named 'encomm_synapse.analysis'` (1 collection error).
- Read `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (D1, D4–D6, D9) and the S05
  sources (`runner/`, `server/tests.py`, `server/app.py`, `view/aggregate.py`, `web/app.js`).
- Read `tests/test_acceptance_s06.py` as the incoming contract (score `0.57735`, the
  `tests/fixtures/py_failing` tracing run and `--rootdir={root}` in `status.command`).

## 3. Files created or changed

Created:

- `src/encomm_synapse/analysis.py` — `to_graph_test_id`, `to_pytest_node_id`, `is_test_node`,
  `select_tests` (`Selection`), `suspects` (`Suspect`, Ochiai), `suspect_scores`.
- `tests/test_analysis.py` — 7 tests (id conversions both ways, decorator fallback, the 6-step
  limit, `coverage`/`static`/`mixed`/`none`, changed tests select themselves, >300 selected is
  skipped, Python < 3.12 runs untraced).

Changed:

- `src/encomm_synapse/store.py` — `SCHEMA_VERSION = "3"`; `test_coverage` and `test_status` tables
  (plus `test_coverage_node` index); `replace_coverage(Mapping[str, Iterable[str]])`,
  `coverage_by_node`, `coverage_counts`, `set_test_statuses`.
- `src/encomm_synapse/runner/adapters.py` — `{root}` placeholder in `Adapter.resolve`,
  `--rootdir={root}` in the default pytest command, `TestConfig.auto_run: bool | None`,
  `auto_run_enabled(config, adapter)` (explicit value wins, otherwise on when an adapter exists).
- `src/encomm_synapse/runner/run.py` — `RunSummary.traced`/`.selection`; plugin install into
  `state_dir/plugin`, cached 3.12+ probe, `-p synapse_trace` after `pytest`, `PYTHONPATH` +
  `SYNAPSE_TRACE_OUT`; selection → pytest node ids (files only above 20 000 joined chars);
  `_ingest` (innermost node, decorator fallback, self-coverage excluded, batched coverage/status
  writes); `suspicion.updated` after `test.run.finished`; trace files pruned with the newest 5 runs;
  `test.run.started` carries `traced` and `selection`.
- `src/encomm_synapse/server/tests.py` — auto-run defaults on for projects with an adapter;
  `notify_change(changed ids)` debounces 2 s and accumulates ids; `select_tests` per fired timer;
  `MAX_AUTO_TESTS = 300` → `test.selection.skipped`; `status` gains `selection`, `coverage_tests`,
  `coverage_nodes`; `start(trigger, selection)`; `POST /api/tests/run?trigger=map`; `__test__ = False`.
- `src/encomm_synapse/server/app.py` — `GET /api/suspects`; watcher forwards changed ids.
- `src/encomm_synapse/server/hub.py` — same changed-id forwarding for mounted projects.
- `src/encomm_synapse/view/aggregate.py` — per-node `suspicion` (highest member score) and view
  cache invalidation on `suspicion.updated`.
- `src/encomm_synapse/web/index.html` — Map tests button, `coverage N tests` counter, SUSPECTS
  panel, `suspect heat` legend.
- `src/encomm_synapse/web/app.js` — amber→red heat halo, suspects panel (top 10, score bar,
  failed/passed, click → `symbols` of that file with the symbol selected), `auto · N tests` pill,
  live `suspicion.updated`, feed notice for `test.selection.skipped`, failing-point label centred
  under the node.
- `src/encomm_synapse/web/styles.css` — heat/legend/panel styles; detail and hover cards moved to
  `right: 366px` so the SUSPECTS panel stays reachable.
- `tests/test_server.py` — auto-run after `node.changed` runs only the selection (30 s poll).

Not touched: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `docs/**`, `tests/test_acceptance_s0*.py`,
`tests/fixtures/**`, `web/vendor/**`, `runner/synapse_trace.py`, `handoffs/**` (except this report).

## 4. Gate outputs (last line of each)

```text
uv run pytest                 102 passed in 32.26s
uv run ruff check .           All checks passed!
uv run ruff format --check .  48 files already formatted
uv run mypy src tests         Success: no issues found in 45 source files
```

`tests/test_acceptance_s06.py`: `4 passed`.

## 5. Manual check on `C:\Users\xampos\Desktop\Encomm-Kalhas` (read-only)

1. `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short` before:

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

2. One test file with tracing. The target was indexed (473 files, 11 597 nodes, 32 881 edges,
   8.8 s), then `TestRunner` ran the 30 tests of `tests/test_colony_ui.py` twice — once traced, once
   with the version probe forced off (monkeypatched `_supports_tracing`):

| run | id | traced | totals | duration |
|---|---|---|---|---|
| traced | `6d4e2b4a528640d4` | `true` | 30 tests, 30 passed, 0 failed/errors/skipped | 4 010 ms |
| untraced | `e075a175413a4f6e` | `false` | 30 tests, 30 passed, 0 failed/errors/skipped | 3 767 ms |

Tracing overhead: **243 ms on 30 tests (≈6.5 %)**. Coverage written: **564 rows**, i.e.
30 tests × 149 distinct covered nodes (`coverage_tests = 30`, `coverage_nodes = 149`).
Top 5 suspects: **none** — every test passed, so every Ochiai score is 0 and `/api/suspects`
returns `[]`. The most-covered nodes were `kalhas/adapters/mocks/legion.py::MockLegionAdapter.__init__`,
`kalhas/adapters/mocks/nexus.py::MockNexusAdapter.__init__`, `kalhas/api/app.py::create_app`,
`kalhas/api/errors.py::register_error_handlers` and
`kalhas/api/errors.py::register_request_id_middleware` (19 tests each).

3. `select_tests(state, ["kalhas/adapters/mocks/legion.py::MockLegionAdapter.__init__"])` →
   **19 tests**, `source = "coverage"` (all of them from `tests/test_colony_ui.py`).
4. `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short` after: **byte-identical** to
   step 1 (same 4 modified files, same 6 untracked entries; 10 lines, no new ones). The ignored
   listing is unchanged as well.

UI check on the fixture (`tests/fixtures/py_failing` served on `127.0.0.1:8799`): pill
`✗ 1 FAILED`, `coverage 3 tests`, SUSPECTS panel with 3 rows at `0.577`
(`total`, `add_all`, `checked`), legend `suspect heat 3`, warm halos on those nodes, failing-point
label under the chain, no console errors. **Map tests** produced `trigger: "map"`, `traced: true`,
`selection: null`, totals 3/2/1 and `--rootdir=<root>` in the recorded command.

## 6. Choices where the prompt was silent or ambiguous

- **Schema bump**: `SCHEMA_VERSION` `"2"` → `"3"` with the existing rebuild-on-mismatch policy, so
  an old state directory drops and re-creates its tables; the target cache is re-indexed once.
- **Batched writes**: coverage and status are written with two `executemany` calls per run instead
  of one commit per test (8 911-row suites).
- **`auto_run` tri-state**: persisted value is `bool | None`; `None` means "on when an adapter
  exists". `PUT /api/tests/config` keeps stored fields that the request omits, so an existing
  `tests.json` with `auto_run: false` still wins.
- **Tracing scope**: only the `pytest` adapter, and only when `{python}` is 3.12+; the probe result
  is cached per interpreter path, so a non-pytest target is never given the plugin.
- **Plugin install**: compare bytes and rewrite only when different, so a re-run does not touch the
  file.
- **Selection overflow**: above 20 000 joined characters, pass the distinct test **files**; the
  loop keeps them unique and sorted.
- **`trigger` values**: `manual` (button), `map` (Map tests), `auto` (watcher). Any other query
  value on `POST /api/tests/run` falls back to `manual`.
- **`suspicion.updated` payload**: `{"suspects": [{node_id, score, failed, passed}]}` (top 20),
  appended after `test.run.finished` so the UI sees the run before the heat.
- **View cache key**: also keyed on the `suspicion.updated` seq, so a partial run refreshes the
  heat without re-indexing.
- **Suspects panel placement**: SUSPECTS sits at `top: 512px` under FAILURES, so the existing
  detail and hover cards moved from `right: 20px` to `right: 366px` to keep the panel clickable.
- **Failing-point label**: uses the last element of `failure_path` (the symbol where the failure
  was raised) instead of the test name, drawn centred below the node.
- **`TestService` / `TestConfig`** get `__test__ = False` so pytest does not try to collect them.

## 7. What did not work and why

- Plain `uv run pytest` cannot create its `tmp_path` base here:
  `PermissionError: [WinError 5]` on `C:\Users\xampos\AppData\Local\Temp\pytest-of-xampos`. Every
  gate and manual run therefore used `TEMP`/`TMP` = `C:\Users\xampos\AppData\Local\Temp\opencode`;
  the gate output above comes from that environment.
- The first `_hit_node` test assumed a hit one line below a definition still belongs to it; the
  specified rule is "innermost containing node", so the assertion was corrected to a line inside
  the function (the decorator fallback is asserted separately).
- `Store.replace_coverage` typed as `dict[str, ...]` rejected the `dict[str, list[str]]` produced by
  `_ingest` under `mypy --strict`; the parameter is now `Mapping[str, Iterable[str]]`.
- The suspects rows are `<button>`s, which only accept phrasing content, so the score bar and the
  counts are `<span>`s with `display: block` instead of `<div>`s.
- `git status` on the target shows pre-existing modifications and untracked files owned by the
  user; SYNAPSE added none (step 4 identical to step 1).
