# S01 — core model, multi-language indexer, CLI and static graph UI

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md` and `docs/decisions/ADR-001-synapse-architecture.md`. They are binding.

**In scope:** the package skeleton, data model, SQLite store with event log, the
multi-language indexer, the CLI (`index`, `serve`, `grammars`), a FastAPI server and a static
(not yet live) graph UI in the browser, and tests.

**Out of scope, do not start:** file watching, WebSocket, live updates, test runners, JUnit,
coverage, suspiciousness, MCP, timeline. Those are later slices.

## Rules

- You are the only writer in this worktree. No git writes of any kind (`add`, `commit`,
  `push`, `stash`, `reset`, `checkout`, `clean`, `restore`).
- Do not edit these reviewer-supplied files (byte-exact): `AGENTS.md`, `pyproject.toml`,
  `uv.lock`, `.python-version`, `.gitignore`, `.gitattributes`, `docs/**`,
  `tests/test_acceptance_s01.py`, `tests/fixtures/**`, `src/encomm_synapse/web/vendor/**`,
  `handoffs/**` (except your report, §9).
- No new dependencies. Everything you need is already in `pyproject.toml` and installed.
- No network. Do not call `tree_sitter_language_pack.download` or `get_parser` for a language
  that is not already downloaded (see §3.2). The owner has already fetched the grammars.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** If something is unclear, take the reading closest to ADR-001
  and this prompt, carry on, and list the choice in your report (§9, item 6). Report
  `BLOCKED` only if a preflight check fails or a gate still fails after you have tried to fix
  it within scope.

## §0 Preflight (read-only)

1. `uv run python -c "import tree_sitter_language_pack as t; print(sorted(t.downloaded_languages()))"`
   must include `javascript`, `python`, `tsx`, `typescript`.
2. `uv run pytest tests/test_acceptance_s01.py` must fail **only** with
   `ModuleNotFoundError: No module named 'encomm_synapse.graph'` (nothing is implemented yet).
3. SHA-256 of `src/encomm_synapse/web/vendor/force-graph.min.js` is
   `f59db59ba92ff5a76ed93d7a4d77a703b176260e5d9cd29f4f8eb4f6c369a629`.

## §1 Package layout (create)

```text
src/encomm_synapse/
  __init__.py          (exists; keep __version__)
  __main__.py          python -m encomm_synapse -> cli.main()
  cli.py
  paths.py
  model.py
  store.py
  graph/__init__.py
  graph/languages.py
  graph/indexer.py
  server/__init__.py
  server/app.py
  web/index.html
  web/app.js
  web/styles.css
```

## §2 Public API (the acceptance test imports exactly these)

- `encomm_synapse.paths`
  - `target_id(root: Path) -> str`: first 16 hex chars of SHA-256 of `root.resolve().as_posix()`.
  - `default_state_dir(root: Path) -> Path`: Windows `%LOCALAPPDATA%\synapse\<target_id>`;
    otherwise `$XDG_STATE_HOME/synapse/<target_id>` or `~/.local/state/synapse/<target_id>`.
  - `db_path(state_dir: Path) -> Path`: `state_dir / "synapse.db"`.
- `encomm_synapse.model` (pydantic v2, `frozen=True`):
  - `Node`: `id: str`, `kind: Literal["file","class","function","method","interface","module","type"]`,
    `lang: str`, `path: str` (POSIX relpath), `name: str`, `qualname: str` (empty for files),
    `start_line: int`, `end_line: int` (1-based, inclusive).
  - `Edge`: `src: str`, `dst: str`, `kind: Literal["contains","calls","references"]`, `confidence: float`.
  - `Event`: `seq: int`, `ts: str` (ISO-8601 UTC), `type: str`, `payload: dict[str, Any]`.
  - `IndexSummary`: `files: int`, `nodes: int`, `edges: int`, `languages: dict[str, int]`,
    `reparsed_files: int`, `removed_files: int`, `skipped_files: int`,
    `missing_grammars: list[str]`, `unresolved_refs: int`, `duration_ms: int`.
- `encomm_synapse.store.Store(db: Path)`: a context manager (`with Store(...) as s:`) that
  creates parent directories and the schema on first use, uses WAL mode, and **closes its
  connection on exit** (Windows file locks). Methods at least: `nodes() -> list[Node]`,
  `edges() -> list[Edge]`, `events_since(after_seq: int) -> list[Event]` (ascending),
  `append_event(type: str, payload: dict[str, Any]) -> Event`. Events are append-only.
- `encomm_synapse.graph.indexer.Indexer(root: Path, state_dir: Path)` with
  `index() -> IndexSummary`. Each call opens and closes its own `Store`; nothing stays open
  after it returns.

Design the rest of the internals as you see fit (tables for files, nodes, edges, raw
references, events).

## §3 Indexing rules (normative; the acceptance test pins them)

### 3.1 File discovery
- If `git -C <root> rev-parse --is-inside-work-tree` prints `true`, the candidate list is
  `git -C <root> ls-files -z --cached --others --exclude-standard`.
- Otherwise walk the tree, skipping directories named `.git .hg .svn node_modules .venv venv
  __pycache__ .mypy_cache .pytest_cache .ruff_cache .tox dist build target .idea .vscode`.
- Paths in identities are POSIX, relative to `root`. Sort candidates for determinism.

### 3.2 Languages
- `lang = tree_sitter_language_pack.detect_language_from_path(path)`.
- Tags query for `lang` = the tags queries of its parents followed by its own:
  `INHERITS = {"typescript": ["javascript"], "tsx": ["javascript"]}`; use
  `get_tags_query(name) or ""` for each and join with `"\n"`. Keep an (initially empty)
  `SUPPLEMENTARY: dict[str, str]` table appended last.
- A file is **indexed** if `lang` is not `None`, the composed query is non-empty, `lang` is in
  `downloaded_languages()`, the query compiles (`tree_sitter.Query(get_language(lang), q)`),
  and the file is at most 1 000 000 bytes. Cache compiled queries and parsers per language.
- Otherwise it is **skipped** (`skipped_files += 1`). If the only reason is that the grammar is
  not downloaded, add `lang` to `missing_grammars` (sorted, unique). Never crash on a
  language; never download.

### 3.3 Nodes
- Every indexed file is a `file` node: `id = relpath`, `name` = file name, `qualname = ""`,
  `start_line = 1`, `end_line = max(1, line_count)` where
  `line_count = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)`.
- Run the query with `tree_sitter.QueryCursor(query).matches(tree.root_node)`. For every
  capture named `definition.<k>` with `k` in `class, interface, module, method, function, type`
  (ignore other `k`, e.g. `constant`, `macro`): the definition range is that captured node;
  the name is the text of the `name` capture of the same match.
- Deduplicate definitions by `(start_byte, end_byte)`; if two kinds collide keep the first in
  this priority: `class, interface, module, method, function, type`.
- Parent = the innermost already-seen definition whose byte range contains this one and is not
  identical (process in order of `start_byte` ascending, then `end_byte` descending).
- A `function` whose parent is a `class` becomes a `method`.
- `qualname` = parent `qualname` + `"."` + name (or just name at top level);
  `id = f"{relpath}::{qualname}"`; on collision append `#2`, `#3`, ... in source order.
- Lines: `start_point.row + 1` and `end_point.row + 1` of the definition node.

### 3.4 Edges
- `contains`: parent definition (or the file node for top-level definitions) → definition,
  `confidence = 1.0`.
- References: captures `reference.call` and `reference.send` give edge kind `calls`;
  `reference.class` gives `references`. Ignore other reference kinds. The name is the `name`
  capture. Deduplicate references per file by `(name start_byte, name, edge kind)`.
- The source of a reference is the innermost definition whose byte range contains the name's
  `start_byte`, otherwise the file node.
- Resolution runs **globally after every index run**, over all stored references, against
  candidates of kind `function`, `method`, `class` whose `name` equals the reference name:
  1. exactly one candidate in the same file → edge with `confidence = 0.9`;
  2. more than one in the same file → unresolved;
  3. none in the same file and exactly one in the whole graph → `confidence = 0.6`;
  4. otherwise unresolved.
- `unresolved_refs` counts unresolved references in the whole graph after the run.
- Edges are unique by `(src, dst, kind)`.

### 3.5 Incremental behavior and events
- Store each indexed file's SHA-256. A file whose hash is unchanged is not re-parsed. A file
  that disappeared (or became skipped) is removed with its nodes, edges and references.
- `reparsed_files` and `removed_files` count this run only; `files`, `nodes`, `edges`,
  `languages` (indexed files per language) and `unresolved_refs` describe the whole stored
  graph after the run.
- Every `index()` appends exactly one event `graph.indexed` whose payload is the summary as a
  JSON object plus `changed_files`: the sorted relpaths re-parsed or removed in this run.

## §4 CLI (`synapse`, argparse, no extra dependency)

- `synapse index PATH [--state-dir DIR]`: prints the summary as JSON (one object) and the
  state directory on stderr. Exit 0.
- `synapse serve PATH [--state-dir DIR] [--port 8765] [--no-index]`: indexes first unless
  `--no-index`, then serves the app with uvicorn on `127.0.0.1` only.
- `synapse grammars list`: prints the downloaded languages, one per line.
- `synapse grammars fetch [LANG ...]`: the **only** command that may download. Default list:
  `python javascript typescript tsx go rust java csharp c cpp php ruby kotlin`. Uses
  `tree_sitter_language_pack.download(names)`.
- Non-existent `PATH` → message on stderr, exit 2.

## §5 Server (`encomm_synapse.server.app.create_app(root: Path, state_dir: Path) -> FastAPI`)

- `GET /` → `web/index.html`; `/static/...` → the `web/` directory (`StaticFiles`).
- `GET /api/health` → `{"status": "ok", "version": __version__}`.
- `GET /api/graph` → `{"nodes": [...], "links": [{"source","target","kind","confidence"}],
  "summary": <latest graph.indexed payload or null>}`; node objects carry every `Node` field
  plus `degree` (count of non-`contains` edges touching the node).
- `GET /api/node/{node_id:path}` → the node, `incoming` and `outgoing` edges, and `snippet`:
  the source lines `start_line..min(end_line, start_line + 59)` read from the target
  (reading is allowed; writing never). Unknown id → 404.
- The server opens a `Store` per request and closes it.

## §6 Web UI (static for now, Obsidian-like)

- Plain HTML/CSS/JS, no build step, no CDN, no external fonts. Load
  `/static/vendor/force-graph.min.js` (global `ForceGraph`).
- Dark theme (background near `#0f1115`), thin low-contrast links, round nodes. Color by
  kind: file gray, class violet, function and method teal, interface/type/module amber.
  Node size from `degree` (for example `1 + Math.log2(1 + degree)`).
- Labels: drawn only above a zoom threshold or for hovered/selected nodes; hover highlights
  the node and its neighbours and dims the rest.
- Header: repository name and the summary counts. Search box: substring match on `id`,
  highlights matches and centres on the first one.
- Toggle **Files only**: shows only file nodes, with file → file links aggregated from
  `calls`/`references` between their definitions (computed client-side).
- Click a node → side panel with id, kind, language, `path:start-end`, incoming and outgoing
  edges (clickable) and the snippet in a `<pre>`.
- Must stay usable at about 10 000 nodes (no labels by default, bounded cooldown).

## §7 Your own tests (in addition to the supplied acceptance test)

- `paths`: `target_id` is stable and 16 hex chars; `db_path` layout.
- Git discovery: copy `py_small` to a temp dir, `git init -q`, write `.gitignore` with
  `ignored/`, add `ignored/x.py` (valid Python with one function); index → no node under
  `ignored/`. (Requires `git`; it is installed.)
- Skipping: a file with no detectable language and a file larger than 1 000 000 bytes are
  counted in `skipped_files` and produce no node.
- Server via `fastapi.testclient.TestClient`: `/api/health`, `/api/graph` (node and link
  counts match the store, `degree` present), `/api/node/...` with snippet, 404 path, `/`
  contains `force-graph.min.js`, and `/static/vendor/force-graph.min.js` is served with the
  SHA-256 from §0.3.
- CLI: `index` prints a JSON summary with exit 0; missing path → exit 2. Run the CLI through
  `cli.main(argv)` in-process (make `main` accept `argv: list[str] | None = None`).
- Read-only: serving and querying a copied fixture leaves its file snapshot unchanged.

## §8 Gates and smoke run

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

Then a read-only smoke run on a real repository (it writes only to the state directory):

```text
uv run synapse index "C:\Users\xampos\Desktop\Encomm-Kalhas"
```

Record the printed summary. If that path is not readable from your sandbox, say so and skip
only this step.

## §9 Report

Write `handoffs/S01/S01_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results (§0).
3. Files created or changed (paths).
4. Gate outputs: the last line of each of the four commands.
5. Smoke run summary JSON (or the reason it was skipped) and its `duration_ms`.
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
