# S02 report — live backend: watcher, node-level changes, events API and WebSocket

## 1. STATUS

`STATUS: COMPLETE`

## 2. Preflight results (§0)

1. `git log -1 --format=%s` → `S02 backend-only prompt and S03 design reference` — matches.
2. `git status --short` → empty — matches.
3. `uv run pytest tests/test_acceptance_s01.py` → `4 passed`; `uv run pytest
   tests/test_acceptance_s02.py` → collection failed only with
   `ImportError: cannot import name 'NodeChange' from 'encomm_synapse.model'` — matches.
   (`pytest` was run with `TEMP`/`TMP` pointing at
   `C:\Users\xampos\AppData\Local\Temp\opencode`; see §7.)

## 3. Files created or changed

Changed:

```text
src/encomm_synapse/model.py            NodeChange (frozen)
src/encomm_synapse/store.py            schema v2 + meta, node_hashes, node(id), edges_of(id),
                                       node_hashes(), latest_seq(), hashes in replace_file /
                                       remove_file / _delete_graph, version-triggered rebuild
src/encomm_synapse/graph/indexer.py    index_with_changes() + _classify_changes /
                                       _has_dirty_descendant / _group_by_path; per-node body
                                       hashes from _analyze(); index() delegates and still
                                       emits only graph.indexed
src/encomm_synapse/server/app.py       lifespan + live watcher, /api/events, WebSocket /ws,
                                       node detail via store.node()/edges_of()
src/encomm_synapse/cli.py              serve --no-watch (watching on by default), watch
                                       subcommand, per-change JSON lines
tests/test_server.py                   repo/client fixtures split, events + WebSocket tests
```

Created:

```text
src/encomm_synapse/live/__init__.py
src/encomm_synapse/live/watcher.py
tests/test_store_schema.py
tests/test_live.py
handoffs/S02/S02_REPORT.md   (this report)
```

No forbidden file was modified: `src/encomm_synapse/web/**`, `tests/fixtures/**`,
`tests/test_acceptance_s01.py` and `tests/test_acceptance_s02.py` are untouched.

## 4. Gate outputs (§5, last line of each)

| Command | Last line | Result |
| --- | --- | --- |
| `uv run pytest` | `36 passed in 11.82s` | PASS |
| `uv run ruff check .` | `All checks passed!` | PASS |
| `uv run ruff format --check .` | `24 files already formatted` | PASS |
| `uv run mypy src tests` | `Success: no issues found in 21 source files` | PASS |

`pytest` ran with `TEMP`/`TMP` set to the writable
`C:\Users\xampos\AppData\Local\Temp\opencode` (see §7.1). No `skip`, `xfail`, `noqa` or
`type: ignore` was added.

## 5. Measurements (§5)

`uv run synapse index "C:\Users\xampos\Desktop\Encomm-Kalhas"`, run twice, target untouched.

Run 1 (state rebuilt after the schema change — full index):

```json
{"files":469,"nodes":11624,"edges":32839,"languages":{"javascript":3,"python":466},"reparsed_files":469,"removed_files":0,"skipped_files":298,"missing_grammars":[],"unresolved_refs":30424,"duration_ms":7090}
```

Run 2 (nothing changed):

```json
{"files":469,"nodes":11624,"edges":32839,"languages":{"javascript":3,"python":466},"reparsed_files":0,"removed_files":0,"skipped_files":298,"missing_grammars":[],"unresolved_refs":30424,"duration_ms":848}
```

Both exited 0 and printed `state: C:\Users\xampos\AppData\Local\synapse\718ad7ddcda619f7` on
stderr. The file/node counts are higher than the S01B measurement because the target repository
itself gained files between the two slices; the state directory is the same one, so run 1 was
indeed the mandatory full rebuild over the old S01 database.

## 6. Choices where the prompt was silent or ambiguous

1. **Snapshot timing in the indexer.** The previous nodes and hashes are read lazily, the first
   time a pass actually replaces or removes a file. A pass with no changes therefore never loads
   the node table (run 2 costs nothing extra), while the first run and every real edit still get
   an exact before/after comparison.
2. **`changed_files` for `node.changed`.** The live layer reads it from the newest stored
   `graph.indexed` event (`latest_event`), i.e. exactly the list `index_with_changes()` just wrote,
   rather than recomputing it. The watcher appends `node.changed` in a fresh `Store` after the
   indexer's own `Store` has closed.
3. **Watcher pass reporting.** `run_once()` is one pass: it indexes, appends `node.changed` when
   there are changes, and returns the list. `start()` does not index immediately, so `watch`
   (explicit `run_once()` first) and `serve` (index before serving) keep their own first-index
   behaviour and no duplicate initial event is emitted.
4. **Debounce shape.** A worker thread waits for the first event, then keeps resetting a
   `debounce_s` timer (0.4 s default) until the tree is quiet, then runs one pass. Any event
   arriving during the pass sets the wake flag and causes exactly one further pass. A lock also
   serialises `run_once()` against the worker, so two passes can never overlap.
5. **Watcher event filtering.** Directory events and paths with a `SKIP_DIRS` component are
   ignored; `event.src_path` is decoded with `os.fsdecode` so byte paths from watchdog are
   handled. Moved events use their source path, which is enough to trigger a rescan.
6. **`/api/events` cap.** The response is the first 500 events after `after`, in sequence order;
   `after` defaults to 0 and negative values behave like 0.
7. **WebSocket receive handling.** A background task keeps one `receive_text()` alive so a
   client disconnect is noticed without cancelling the ASGI receive; the send loop wakes every
   0.25 s, opens a fresh `Store` per poll, and exits cleanly on `WebSocketDisconnect` or
   `RuntimeError` from a send.
8. **`watch` stdout.** Only `NodeChange.model_dump_json()` lines are printed, one per change, in
   the indexer's sorted order; the summary is not printed. The command blocks in a 0.5 s wait
   loop so Ctrl+C is handled promptly on Windows, then `stop()`s the watcher.
9. **Schema rebuild scope.** The version check drops every non-`sqlite_%` table (so an S01
   database loses its graph and event log) and recreates everything, including resetting the
   `events` sequence to 1. `sqlite_sequence` reset errors are ignored because the table only
   exists once an AUTOINCREMENT table has been created.
10. **`index()` and `index_with_changes()`.** `index()` is now a thin wrapper that discards the
    change list, which is what keeps the S01 acceptance test pinned to `graph.indexed`-only
    events.

## 7. What did not work and why

1. **pytest temp root in this sandbox.** As in S01, the default pytest temp root
   (`C:\Users\xampos\AppData\Local\Temp\pytest-of-xampos`) is not accessible and raises
   `PermissionError: [WinError 5]`. All gate runs set `TEMP`/`TMP` to the pre-created writable
   `C:\Users\xampos\AppData\Local\Temp\opencode`; nothing in the repository depends on it.
2. **Real-repository watcher run.** The target repository is read-only by rule, so the watcher
   and `node.changed` were verified on copies of `tests/fixtures/py_small` (real observer with a
   0.2 s debounce, a failing first pass followed by a successful one) instead of by editing
   `Encomm-Kalhas`. The two required `synapse index` measurements were run on the real repository.
3. **No browser.** This slice changes no UI, so nothing browser-side was exercised; the WebSocket
   contract is covered by `TestClient.websocket_connect("/ws?after=0")`.
