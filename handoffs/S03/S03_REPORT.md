# S03 — the map: layered layout, aggregated views and a live canvas UI

## STATUS: COMPLETE

## 1. Preflight

- `git log -1 --format=%s` → `S02: live backend; S03 inputs`
- `git status --short` → empty working tree.
- `uv run pytest tests/test_acceptance_s03.py` before the change failed only with
  `ModuleNotFoundError: No module named 'encomm_synapse.view'` (collection error), as expected.
- Read `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` and every file in
  `handoffs/S03/reference/` (`layout_prototype.py`, `mockup.html`, both mockups).
- Preflight environment needed `TEMP`/`TMP` pointed at
  `C:\Users\xampos\AppData\Local\Temp\opencode` because pytest's default temp root is not
  writable in this sandbox; this is an environment setting, not a repository change.

## 2. Files created or changed

Created:

- `src/encomm_synapse/view/__init__.py` — exports `Placement`, `LayeredLayout`,
  `layered_layout`, `build_view`.
- `src/encomm_synapse/view/layout.py` — Eades weighted feedback-arc-set order, longest-path
  layering over forward edges, 8 alternating barycenter sweeps, `max_row=40` wrapping into
  `sub` rows, unconnected nodes in one extra band.
- `src/encomm_synapse/view/aggregate.py` — `build_view` for `packages|files|symbols`, automatic
  package depth, links over `calls`/`references` only, external in/out counts, boards,
  `changed_at` from the last 2 000 events, and the in-memory view cache.
- `tests/test_view.py` — scope filtering, package depth below the scope, `changed_at`, cache
  identity and invalidation.

Changed:

- `src/encomm_synapse/server/app.py` — `GET /api/view` with `ViewLevel` Literal so an unknown
  level is 422 before the handler runs.
- `src/encomm_synapse/cli.py` — §0A: `synapse watch` indexes synchronously first, prints the
  summary JSON to stderr, starts the watcher inside `try`, and returns 0 on Ctrl-C only.
- `src/encomm_synapse/live/watcher.py` — §0A: `root.resolve()` and a cold-start guard so the
  initial index pass returns the changes but appends no `node.changed` event and fires no
  callback.
- `src/encomm_synapse/web/index.html`, `web/styles.css`, `web/app.js` — full rewrite as the
  canvas map: header/live dot, boards, breadcrumb, stats, layer bands, halo/ring/core nodes,
  Bézier links, pan/wheel/buttons, hover card, detail panel with snippet, live feed, search,
  WebSocket with back-off, 8 s pulse/dot animation and 10 min blue tint. No physics, no
  external assets; `web/vendor/force-graph.min.js` is untouched and never referenced.
- `tests/test_live.py` — cold start reports changes without appending `node.changed`.
- `tests/test_cli.py` — `synapse watch` keeps stdout empty, writes the summary to stderr, starts
  and stops the watcher once, and appends no `node.changed` event.
- `tests/test_server.py` — `/` serves the new UI, does not reference `force-graph.min.js`,
  `/static/app.js` and `/static/styles.css` are served, and the vendored file still has its
  pinned SHA-256.

## 3. Gates (last line of each command)

```text
uv run pytest                      52 passed in 13.80s
uv run ruff check .                All checks passed!
uv run ruff format --check .       29 files already formatted
uv run mypy src tests              Success: no issues found in 26 source files
```

Also `node --check src/encomm_synapse/web/app.js` → syntax OK.

## 4. Measurements

Target: `C:\Users\xampos\Desktop\Encomm-Kalhas`, read-only, indexed into
`%TEMP%\opencode\s03-measure` (index: 475 files, 11 683 nodes, 32 997 edges, 31 037 unresolved
refs, 6.97 s). Timed through `TestClient(create_app(root, state))`, cache cleared between the
two levels.

| Request                          | First call | Cached call | Nodes | Links | Extra                       |
| -------------------------------- | ---------: | ----------: | ----: | ----: | --------------------------- |
| `/api/view?level=packages`       |  254.52 ms |     5.99 ms |    13 |    44 | depth 2, 8 layers, boards 5 |
| `/api/view?level=files`          |  266.73 ms |     7.35 ms |   475 |  2 454 | 33 layers                   |

The cached call still pays one SQLite read of the latest `graph.indexed` seq; positions, nodes
and links are not recomputed. The uncached `files` view is well under the 1 s budget.

## 5. Choices made where the prompt was silent or ambiguous

- **Cache key**: stored as `(resolved db path, level, scope) → (graph.indexed seq, view)`. This
  is equivalent to the required `(level, scope, graph.indexed seq)` key but cannot collide
  between two observed repositories in one process. On a hit the response `seq` is refreshed to
  `Store.latest_seq()` while the same view object is returned, so `seq` stays "latest event
  seq" as §2 requires.
- **Scope normalisation**: a `scope` with surrounding `/` is stripped once in `build_view`;
  `scope` itself is echoed cleaned in the response. `build_view` raises `ValueError` for an
  unknown level, and FastAPI's Literal rejects it with 422 first.
- **Boards**: computed from all nodes of the repository, not just the scoped subset, so the
  boards bar is stable on every level and scope.
- **Symbols breadcrumb**: enabled only when the current view is a package/file-scoped symbol
  view (the only way symbols are entered). An unscoped symbols layout is 11 000+ nodes, which
  is the exact failure this slice replaces; `Architecture` and `Files` crumbs always navigate,
  and `Escape` goes up one level.
- **Detail panel placement**: directly below the feed (`top: 266px`) with the feed body capped
  at 220 px, so the two never overlap at 1080p; both scroll independently.
- **Label threshold**: the top-25 %-by-size rule for labels is computed over non-package nodes;
  packages are always labelled, as specified.
- **Live tint keying**: a change id is stored both under the changed node id and under the id of
  the member of the current view that contains it (package by the view's depth, file by path,
  symbol by id), so aggregated members tint and pulse too.
- **Refetch on `graph.indexed`**: only when `changed_files` is non-empty, and it keeps pan/zoom
  because positions are deterministic; explicit navigation resets the camera.
- **Line/node widths**: stroke widths are divided by the current zoom inside the transformed
  context, keeping screen-space weight constant at any zoom.
- **Statistics**: `changed · 10 min` counts `node.changed` events in the last 10 minutes;
  `unresolved refs` comes from the latest `graph.indexed` summary.
- **Defensive layout input**: non-positive weights, self-loops and endpoints outside the node
  set are dropped before ordering; this cannot change the acceptance cases.
- **§0A watch behaviour**: `synapse watch` prints the initial summary as JSON on stderr (stdout
  stays a pure change stream) and never replays the initial graph as changes; a cold
  `LiveIndexer` pass returns changes but suppresses the event/callback.

## 6. Anything that did not work

Nothing failed. The only surprises were environmental: pytest needs an explicit writable `TEMP`
in this sandbox, and `ruff format` wanted one line of `layout.py` rewrapped (fixed before the
gates). The vendored `force-graph.min.js` remains byte-exact and is not loaded by the UI.
