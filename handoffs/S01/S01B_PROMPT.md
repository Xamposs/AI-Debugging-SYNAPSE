# S01B — CLI, server and the static graph UI

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, and the code from
S01A (`src/encomm_synapse/{paths,model,store}.py`, `src/encomm_synapse/graph/`).

**Goal of this slice:** `synapse index`, `synapse serve` and `synapse grammars` work, and
`synapse serve <repo>` shows the repository as an Obsidian-like graph in the browser.

**In scope:** first the two S01A review fixes (§0A), then `cli.py`, `__main__.py`, `server/`, `web/index.html`, `web/app.js`,
`web/styles.css` and their tests. Small additive changes to `store.py` (for example a method
to read the latest `graph.indexed` event) are allowed.

**Out of scope, do not start:** file watching, WebSocket, live updates, test runners, JUnit,
coverage, MCP. Do not change indexing behavior; `tests/test_acceptance_s01.py` must still pass
unchanged.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s01.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `handoffs/**` (except your report, §7).
- No new dependencies. No network: the UI loads nothing from a CDN, no external fonts. The
  only code path that may download is `synapse grammars fetch`.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** Take the reading closest to ADR-001 and this prompt, carry
  on, and list the choice in your report (§7 item 6).

## §0 Preflight (read-only)

1. `uv run pytest` passes (S01A is in place).
2. SHA-256 of `src/encomm_synapse/web/vendor/force-graph.min.js` is
   `f59db59ba92ff5a76ed93d7a4d77a703b176260e5d9cd29f4f8eb4f6c369a629`.
3. SHA-256 of `tests/test_acceptance_s01.py` is
   `bf75a3e3a7bd19e3a1f474ee54e478e3c3e662b8d305e28a5b9c6c3da1156096` (the reviewer annotated
   two locals in `_graph()`; nothing else changed).

## §0A Fixes from the S01A review (do these first, before §1)

1. **Size limit bypassed by the language cache (bug).** In
   `graph/languages.py`, `LanguageRegistry.plan()` returns the cached plan before it checks
   `size > MAX_FILE_BYTES`. Once one small Python file has been seen, a later Python file over
   1 000 000 bytes is indexed. Check the size first, then the cache. Regression test in
   `tests/test_indexer_discovery.py`: copy `py_small`, add `zzz_big.py` whose bytes are
   `b"def huge() -> int:\n    return 1\n" + b"x = 1\n" * 200_000`; index →
   `skipped_files == 1`, `files == 4`, and no node id starts with `zzz_big.py`. (The name
   sorts after the small files on purpose.)
2. **Remove the `TYPE_CHECKING` widening in `model.py`.** The reviewer fixed the acceptance
   test instead (§0.3), so `NodeKind` and `EdgeKind` must be the plain `Literal` aliases
   again, with no `TYPE_CHECKING` branch. Then fix the resulting `mypy` error in
   `graph/indexer.py` (`kind` is a `str` where `NodeKind` is expected) by typing it properly,
   for example with a `dict[str, NodeKind]` that maps capture suffixes to kinds. Do not use
   `cast` or `Any` to silence it.

Run the four gates after §0A before continuing.

## §1 CLI (`src/encomm_synapse/cli.py`, argparse)

`main(argv: list[str] | None = None) -> int`; `__main__.py` calls
`raise SystemExit(main())`. The `synapse` script entry point already points to
`encomm_synapse.cli:main`.

- `synapse index PATH [--state-dir DIR]`: runs the indexer, prints the summary as one JSON
  object on stdout, prints `state: <dir>` on stderr, returns 0.
- `synapse serve PATH [--state-dir DIR] [--port 8765] [--no-index]`: indexes first unless
  `--no-index`, then runs `uvicorn.run(app, host="127.0.0.1", port=port)`. Never bind to any
  other host.
- `synapse grammars list`: prints `downloaded_languages()`, sorted, one per line; returns 0.
- `synapse grammars fetch [LANG ...]`: calls `tree_sitter_language_pack.download(names)`.
  Default names: `python javascript typescript tsx go rust java csharp c cpp php ruby kotlin`.
- `PATH` that is not an existing directory → message on stderr, return 2.
- Default state dir: `paths.default_state_dir(PATH)`.

## §2 Server (`src/encomm_synapse/server/app.py`)

`create_app(root: Path, state_dir: Path) -> FastAPI`. Open a `Store` per request and close it.

- `GET /` → `web/index.html`. Mount the `web/` directory at `/static` (`StaticFiles`).
- `GET /api/health` → `{"status": "ok", "version": encomm_synapse.__version__}`.
- `GET /api/graph` →
  `{"nodes": [...], "links": [{"source", "target", "kind", "confidence"}], "summary": ...}`.
  Each node object has every `Node` field plus `degree`: the number of `calls`/`references`
  edges touching it (in or out). `summary` is the payload of the latest `graph.indexed`
  event, or `null`.
- `GET /api/node/{node_id:path}` → `{"node", "incoming", "outgoing", "snippet"}`. `incoming`
  and `outgoing` are lists of edge objects. `snippet` is the text of source lines
  `start_line` to `min(end_line, start_line + 59)` of the node's file under `root` (read in
  binary, decode UTF-8 with `"replace"`). Unknown id → 404.
- Reading target files is allowed; writing anything inside `root` is never allowed.

## §3 Web UI (`web/index.html`, `web/app.js`, `web/styles.css`)

Plain HTML, CSS and JavaScript (ES2020), no build step. Load
`/static/vendor/force-graph.min.js`, which defines the global `ForceGraph`. Its API:
`const graph = new ForceGraph(element).graphData({nodes, links})` (this is the 1.52 API;
do not use the old `ForceGraph()(element)` form), with `.nodeId("id")`, `.nodeVal(fn)`,
`.nodeColor(fn)`, `.nodeLabel(fn)`, `.linkColor(fn)`, `.onNodeClick(fn)`,
`.onNodeHover(fn)`, `.nodeCanvasObjectMode(() => "after")` with `.nodeCanvasObject(fn)` for
labels, `.zoom()`, `.centerAt(x, y, ms)`, `.cooldownTicks(n)`, `.width(w)`, `.height(h)`.

Look and behavior:

- Full-window dark canvas (background `#0f1115`), thin low-contrast links, round nodes.
- Node color by kind: `file` `#8a8f98`, `class` `#a78bfa`, `function` and `method`
  `#2dd4bf`, `interface`/`type`/`module` `#fbbf24`. Size: `1 + Math.log2(1 + degree)`.
- `contains` links dimmer than `calls`/`references` links.
- Labels: draw a node's `name` only when the zoom is above about 2.5, or when the node is
  hovered or selected. Hover highlights the node and its neighbours and dims everything else.
- Header bar: repository name (from the summary or the root folder name) and counts of files,
  nodes, edges and unresolved references.
- Search box: case-insensitive substring match on `id`; highlights matches and centres on the
  first one; Escape clears.
- Toggle **Files only**: shows only `file` nodes, with file → file links aggregated from
  `calls`/`references` between their definitions (computed in the browser; one link per pair).
- Click a node → right side panel with id, kind, language, `path:start-end`, incoming and
  outgoing edges (each clickable to select that node) and the snippet in a `<pre>`, fetched
  from `/api/node/...` (URL-encode the id with `encodeURIComponent`).
- About 10 000 nodes must stay usable: no labels by default, `cooldownTicks(300)`.

## §4 Your own tests

- `tests/test_server.py` with `fastapi.testclient.TestClient`, on a temp copy of
  `tests/fixtures/py_small` indexed into a temp state dir:
  - `/api/health` → 200 and the version.
  - `/api/graph` → 12 nodes, 14 links, every node has `degree`;
    `pkg/store.py::Store.put` has `degree == 2`.
  - `/api/node/pkg/store.py::Store.put` → 200, `snippet` starts with `    def put(`, one
    incoming `calls` edge from `pkg/service.py::run`.
  - `/api/node/does/not::exist` → 404.
  - `/` → 200 and contains `force-graph.min.js`;
    `/static/vendor/force-graph.min.js` → 200 with the SHA-256 from §0.2.
  - The temp copy's file snapshot (relpath → SHA-256) is identical before and after.
- `tests/test_cli.py` (call `cli.main([...])` in-process, use `capsys`):
  - `index <copy of py_small> --state-dir <tmp>` → 0 and stdout parses as JSON with
    `"nodes": 12`.
  - `index <missing dir>` → 2.
  - `grammars list` → 0 and output contains `python`.
  - Do **not** test `serve` by starting a real server, and do not test `grammars fetch`.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Smoke run

```text
uv run synapse index "C:\Users\xampos\Desktop\Encomm-Kalhas"
```

Record the JSON. Do not leave a server running at the end of your session.

## §7 Report

Write `handoffs/S01/S01B_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results (§0).
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. Smoke run JSON (or why it was skipped).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
