# S02 — live backend: file watcher, node-level changes, events API and WebSocket

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (D2, D5, D7), and the
existing code in `src/encomm_synapse/`.

**Goal of this slice:** while any agent or human edits files in the target repository,
SYNAPSE detects within about two seconds which functions changed and streams those changes to
any client over a WebSocket. The new map UI that consumes this stream is the next slice (S03);
**do not change the web UI in this slice.**

**In scope:** node-level change detection, a watcher, `node.changed` events, the events API and
WebSocket stream, `synapse watch`, `synapse serve` watching by default, and tests.

**Out of scope, do not start:** any change under `src/encomm_synapse/web/`, running tests,
JUnit, failures, coverage, suspiciousness, MCP, timeline.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s01.py`, `tests/test_acceptance_s02.py`,
  `tests/fixtures/**`, `src/encomm_synapse/web/**`, `handoffs/**` (except your report).
- No new dependencies (`watchdog` is already installed). No network. Server on `127.0.0.1` only.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- `Indexer.index()` must keep emitting **only** `graph.indexed` events (the S01 acceptance test
  pins this). `node.changed` is appended by the live layer (§3), not by `index()`.
- **Do not stop for ambiguity.** Take the reading closest to ADR-001 and this prompt, carry
  on, and list the choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S02 backend-only prompt and S03 design reference`.
2. `git status --short` → empty.
3. `uv run pytest tests/test_acceptance_s01.py` passes; `uv run pytest tests/test_acceptance_s02.py`
   fails only with `ImportError` for `NodeChange`.

## §1 Node-level change detection

1. `model.py`: add
   `NodeChange(id: str, change: Literal["added", "removed", "modified"], kind: NodeKind, path: str)`,
   frozen like the other models.
2. Body hash per node: SHA-256 of the node's bytes, `data[start_byte:end_byte]` for
   definitions and the whole file for file nodes. Store it in a new table
   `node_hashes(id TEXT PRIMARY KEY, sha256 TEXT NOT NULL)`, written and deleted together with
   the node in `replace_file` / `remove_file`. Do not add it to `Node`.
3. Schema version: add `meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)` with
   `schema_version = "2"`. When `Store` opens a database whose version is missing or different,
   drop **all** tables and recreate the schema (the state directory is a cache; this also
   upgrades the S01 databases on the owner's machine).
4. `Indexer.index_with_changes() -> tuple[IndexSummary, list[NodeChange]]`; `index()` calls
   it and returns only the summary. Classification, over the nodes of re-parsed and removed
   files only:
   - **added**: the id did not exist before the run;
   - **removed**: the id existed before and does not exist after;
   - **modified**: the id exists before and after, its body hash changed, **and** no other
     node of the same file that is its descendant was added, removed or had its hash changed.
     A file node's descendants are all other nodes of that file; a definition's descendants
     are the nodes of the same file whose `qualname` starts with its `qualname + "."`.
   - Sort the list by `(id, change)`.
   This makes an edit inside a method report only the method, and a pure line shift report
   only the file. `tests/test_acceptance_s02.py` pins these rules; the reviewer verified them.

## §2 Watcher (`src/encomm_synapse/live/watcher.py`)

- `LiveIndexer(root: Path, state_dir: Path, debounce_s: float = 0.4)` with `start()`,
  `stop()` and `run_once() -> list[NodeChange]`.
- `watchdog.observers.Observer`, recursive on `root`. Ignore events whose relative path has a
  component in the indexer's `SKIP_DIRS` (reuse that constant). Ignore directory-only events.
- Debounce: after the last relevant event, wait `debounce_s` with no new events, then run one
  indexing pass on a single worker thread. Never run two passes at once; events that arrive
  during a pass schedule exactly one more pass.
- Each pass: `index_with_changes()`; if the change list is non-empty, append one event
  `node.changed` with payload
  `{"changes": [<NodeChange.model_dump()>...], "changed_files": <same list as graph.indexed>}`
  (so the order in the log is `graph.indexed` then `node.changed`).
- Every pass opens and closes its own `Store` (SQLite connections are per thread).
- Exceptions inside a pass are logged to stderr and never kill the watcher.

## §3 Server and CLI

- `create_app(root, state_dir, live: LiveIndexer | None = None)`: when `live` is given, start
  it on application startup and stop it on shutdown (FastAPI lifespan).
- `GET /api/events?after=<seq>` → events after `seq` (at most 500), for catch-up and tests.
- `WebSocket /ws?after=<seq>`: on connect, send every event after `seq` (default: the latest
  `seq` at connect time, i.e. only new events), then poll the store every 0.25 s and send each
  new event as one JSON text message (`Event.model_dump()`). Open and close a `Store` per poll.
  Close cleanly when the client disconnects.
- Make `/api/node/{id}` read only what it needs (no full `nodes()`/`edges()` scans per click):
  add store methods `node(id)`, `edges_of(id)`.
- CLI:
  - `synapse serve PATH [...] [--no-watch]`: watching is **on** by default.
  - `synapse watch PATH [--state-dir DIR]`: headless; indexes once, then prints every
    `node.changed` change as one JSON line on stdout until Ctrl+C.

## §4 Tests

- `tests/test_acceptance_s02.py` (supplied) must pass unchanged.
- `tests/test_store_schema.py`: a database created with a different `schema_version` is
  rebuilt on open (old rows gone, schema present).
- `tests/test_live.py`:
  - `run_once()` after editing `Store.put` in a copy of `py_small` appends `graph.indexed`
    then `node.changed` with the single change `pkg/store.py::Store.put` / `modified`.
  - Real watcher: `start()` on a copy with `debounce_s=0.2`, edit a file with `write_bytes`,
    poll `events_since` for up to 15 s until a `node.changed` event appears; then `stop()`.
    No sleeps longer than 0.1 s in a loop.
  - An exception raised inside a pass (monkeypatch the indexer) does not stop the watcher; a
    later edit still produces `node.changed`.
- `tests/test_server.py` additions: `/api/events?after=0`; WebSocket via
  `TestClient.websocket_connect("/ws?after=0")` receives the existing `graph.indexed` event;
  an event appended to the store after connecting is received within 3 s.

## §5 Gates and measurements

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

Measure on the real repository (read-only; never edit it). Run this twice and report both
`duration_ms` values: the first run rebuilds the state after the schema change (full index),
the second has no changes.

```text
uv run synapse index "C:\Users\xampos\Desktop\Encomm-Kalhas"
```

## §6 Report

Write `handoffs/S02/S02_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. Measurements (§5).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
