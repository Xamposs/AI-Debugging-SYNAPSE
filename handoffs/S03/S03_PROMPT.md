# S03 — the map: layered layout, aggregated views and a live canvas UI

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, the existing code,
and **the design reference in `handoffs/S03/reference/`**: `mockup_architecture.png`,
`mockup_files.png` (what the UI must look like), `mockup.html` (a static prototype of the
look) and `layout_prototype.py` (a working prototype of the layout algorithm).

**Why this slice exists:** the S01 force-directed graph renders 11 000 nodes and 32 000 links
with live physics and freezes the browser on a real repository; and a hairball explains
nothing. The new map shows **aggregated, layered views** (packages → files → symbols) with
positions computed once on the server, no physics, and draws only what is asked for.

**In scope:** the S02 review fixes (§0A), `view/layout.py`, `view/aggregate.py`, `GET /api/view`,
a complete rewrite of `web/index.html`, `web/app.js`, `web/styles.css` as a Canvas 2D map, live
signals on the map, and tests.

**Out of scope, do not start:** running tests of the target, JUnit, failures, coverage,
suspiciousness, MCP, timeline scrubbing.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s0*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `handoffs/**` (except your report).
- No new dependencies, Python or JavaScript. **No external JS library**: the UI is plain
  JavaScript on a `<canvas>`. Do not load `force-graph.min.js` any more (leave the vendored
  file in place). No CDN, no external fonts.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** Take the reading closest to this prompt and the reference
  images, carry on, and list the choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S02: live backend; S03 inputs`.
2. `git status --short` → empty.
3. `uv run pytest tests/test_acceptance_s03.py` fails only with
   `ModuleNotFoundError: No module named 'encomm_synapse.view'`.

## §0A Fixes from the S02 review (do these first)

1. **`synapse watch` prints the first pass twice and floods it.** In `cli._watch`, the initial
   pass prints through both the `on_changes` callback and the return value of `run_once()`.
   Make the initial pass a plain `Indexer(root, state_dir).index()` whose summary JSON goes to
   **stderr**; only later changes are printed on stdout, once each.
2. **No `node.changed` for a cold start.** In `LiveIndexer._pass`, if the store had no nodes
   before the pass (first index of a fresh state dir), do not append `node.changed` and do not
   call `on_changes`; still return the change list.
3. `LiveIndexer.__init__` stores `root.resolve()`; remove the duplicated `return 0` in
   `cli._watch`.
4. Tests: `watch` prints nothing on stdout for the initial pass (call `cli.main` in a thread or
   test `_watch`'s parts; your choice), and a cold-start `_pass` appends no `node.changed`.

## §1 Layout (`src/encomm_synapse/view/layout.py`)

Port `handoffs/S03/reference/layout_prototype.py` into a typed, deterministic module:

```python
@dataclass(frozen=True)
class Placement:
    layer: int
    sub: int      # sub-row inside the layer (wide layers wrap)
    x: float      # position inside its sub-row, (i + 0.5) / n, strictly between 0 and 1

@dataclass(frozen=True)
class LayeredLayout:
    placements: dict[str, Placement]
    layers: int                    # number of layers of connected nodes
    unconnected_layer: int | None  # == layers when some nodes have no edge, else None

def layered_layout(
    nodes: Iterable[str], weights: Mapping[tuple[str, str], int], max_row: int = 40
) -> LayeredLayout: ...
```

Algorithm (normative):

1. Ignore self loops and non-positive weights. Connected nodes are endpoints of remaining
   edges; the others are **unconnected**.
2. Order the connected nodes with the weighted greedy feedback-arc-set heuristic of Eades, Lin
   and Smyth: repeatedly remove all sinks (prepend to the right list) and all sources (append to
   the left list), scanning candidates in sorted order; when neither exists, move to the left
   list the node with the largest `sum(out weights) - sum(in weights)` among the remaining
   ones, taking the first in sorted order on ties. Order = left + reversed(right).
3. Forward edges are those whose source comes earlier in the order. Layer = longest path over
   forward edges (sources at 0). Back edges are kept for drawing but ignored for layering.
4. Within each layer, start from the order, then run 8 barycenter sweeps (even sweeps top to
   bottom, odd sweeps bottom to top): sort each layer by the mean normalized position of its
   neighbours in other layers, ties broken by node id.
5. Unconnected nodes form one extra band at `layers`, sorted by id.
6. Any layer with more than `max_row` nodes wraps into sub-rows of `max_row`, in order.

`tests/test_acceptance_s03.py` pins the behaviour; 600 nodes and 3 000 edges must take under
2 s (the reference implementation takes about 0.1 s).

## §2 Aggregated views (`src/encomm_synapse/view/aggregate.py`) and `GET /api/view`

`GET /api/view?level=packages|files|symbols&scope=<posix prefix>` (any other level → 422).
`scope` keeps only nodes whose `path == scope` or starts with `scope + "/"`; empty = all.

- **Grouping key per level**
  - `packages`: the file's directory truncated to `depth` components
    (`"/".join(dir_parts[:depth])`), or `"(root)"` for files at the top level.
    `depth` is automatic: with `base` = number of components in `scope` (0 if empty), try
    `d = base+1 … base+6`; pick the smallest `d` whose number of groups is between 12 and 60;
    if none, pick among the `d` with at most 60 groups the one with the most groups (smallest
    `d` on ties); if every `d` exceeds 60, use `base+1`.
  - `files`: the file path.
  - `symbols`: the node id, for non-file nodes only.
- **Links**: over `calls` and `references` edges (never `contains`), where both endpoints map
  to different members of the view: `weight` = count, plus separate `calls` and
  `references` counts. An edge with only one endpoint inside the view adds 1 to that member's
  `external_out` (source inside) or `external_in` (target inside).
- **Nodes**: `id`, `label`, `kind`, `files`, `symbols`, `size`, `layer`, `sub`, `x`,
  `external_in`, `external_out`, `changed_at` (ISO time of the latest `node.changed` that
  touched a member, or `null`; look back at most 2 000 events).
  - package: `kind="package"`, `label` = group id, `files` = distinct files, `symbols` =
    non-file nodes, `size` = `symbols`;
  - file: `kind="file"`, `label` = file name, `files` = 1, `symbols` = its non-file nodes,
    `size` = `symbols`;
  - symbol: `kind` = the node kind, `label` = `qualname`, `files = symbols = 0`, `size` = its
    number of `calls`/`references` edges in the whole graph.
- **Layout**: `layered_layout(members, {pair: weight})` with **all** links, so positions do not
  move when the UI shows fewer lines.
- **Response**: `{"level", "scope", "depth" (null unless packages), "layers",
  "unconnected_layer", "nodes", "links" (sorted by weight desc, then source, then target),
  "boards", "seq"}`. `boards` = one entry per top-level directory of the whole repository
  (`"(root)"` for top-level files): `{"scope", "label", "files", "symbols"}`, sorted by
  `symbols` desc then `scope`. `seq` = the latest event seq (add `Store.latest_seq()` if
  missing).
- **Cache** the computed view in memory, keyed by `(level, scope, latest graph.indexed seq)`,
  so repeated requests and panning never recompute. On the real repository the `files` view
  must be computed in under 1 s.

## §3 The map UI (rewrite `web/index.html`, `web/app.js`, `web/styles.css`)

Match `mockup_architecture.png` and `mockup_files.png`. Concretely:

- **Header**: `// SYNAPSE` in amber small caps, repository name + `map`, and on the right a
  live dot (green when the WebSocket is connected, red otherwise) with `live · watching N files`.
- **Boards bar** (tabs): `ALL` first, then one tab per `boards` entry, each showing its label
  and `N files · M symbols`; the active tab has an amber underline. A tab sets `scope`.
- **Breadcrumb + level**: `Architecture › Files › Symbols` with the current scope path; the
  current level is highlighted; clicking a crumb goes back to it.
- **Stats row** (monospace): files, symbols, edges, `changed · 10 min`, unresolved refs (from
  the latest summary).
- **Canvas** (fills the area, `width/height: 100%`, scaled for `devicePixelRatio`):
  - layer bands across the full width, alternating very subtle shades, each labelled at the
    left of the node area: `1  LAYER`, `2  LAYER`…, and `UNCONNECTED` for the extra band;
    sub-rows of a wrapped layer share its band;
  - node area between a left margin of 340 px (the legend panel) and a right margin of 360 px
    (the feed); `x` from the API maps into that area; `y` from layer and sub-row;
  - nodes: soft halo, ring, solid core; radius `3 + 9·sqrt(size / max size)`; colour by kind:
    package `#f0a64a`, file `#2dd4bf`, class `#a78bfa`, function/method `#2dd4bf`, other
    `#fbbf24`; changed recently → blue `#60a5fa` (see live signals);
  - labels: always for packages; for files and symbols when the node is in the top 25 % by
    size, hovered, selected, or the zoom is at least 1.6;
  - links: vertical cubic Bézier curves; forward (target in a lower layer) solid gold
    `rgba(232,194,122,.55)`; backward or same-layer dashed and fainter `.22`; width
    `0.6 + 3.2·sqrt(weight / max weight)`.
- **Pan and zoom**: drag to pan, wheel zooms around the cursor (0.3–6), buttons `+`, `−`,
  `fit` at the bottom right. Redraw only when something changed or an animation runs
  (`requestAnimationFrame` with a dirty flag). No physics.
- **Hover**: highlight the node, its links and its neighbours, dim everything else; a card at
  the bottom right shows the label, kind, size, `in`/`out` link weights and the hint
  `CLICK TO OPEN` (or `CLICK FOR DETAILS` on symbols).
- **Click**: package → `files` level with that package as scope; file → `symbols` level with
  that file as scope; symbol → right side panel with id, kind, `path:start-end`, incoming and
  outgoing edges (clickable) and the snippet from `/api/node/...`. `Escape` or the breadcrumb
  goes up one level.
- **Left panel** (as in the mockup): search box (`/` focuses it): highlights matching nodes
  of the current view by label or id and centres the first; `Enter` opens it. Legend
  `WHAT THE LINES MEAN` with counts in the current view; segmented control
  `HOW MUCH IS DRAWN`: **The largest** (top 15 % of links by weight, at least
  `min(30, all)`), **More** (top 50 %), **Every line**; it filters client-side, positions never
  change. Legend `WHAT IT IS` (package, file, class, function, recently changed).
- **Live signals** (WebSocket `/ws`, reconnect with back-off up to 5 s):
  - on `node.changed`: map every changed symbol to the member of the current view that contains
    it (package by path prefix and depth, file by path, symbol by id). Those members pulse with
    an expanding blue ring for 8 s, their links turn blue and small dots travel along them
    toward the neighbours for the same 8 s, and they keep a blue tint that fades over 10 min.
    Ignore `removed` for the pulse;
  - on `graph.indexed` with a non-empty `changed_files`: refetch the current view; positions
    are deterministic, so keep the zoom and pan;
  - **feed panel** top right (collapsible): newest first, at most 50 rows
    `HH:MM:SS · modified · pkg/store.py::Store.put`; on load, fill it from
    `/api/events?after=max(0, seq-500)`; clicking a row opens the `symbols` level of that
    file and selects the symbol.
- **Performance budget**: on a repository of about 470 files the `packages` and `files`
  views must pan and zoom smoothly; never draw more links than the current
  `HOW MUCH IS DRAWN` allows; skip labels and nodes outside the viewport.

## §4 Tests

- `tests/test_acceptance_s03.py` (supplied) must pass unchanged.
- `tests/test_view.py`: scope filtering for `files` (only `pkg/...` with `scope=pkg`);
  `packages` with a scope uses depths below the scope; `changed_at` is set for the member of a
  `node.changed` and `null` otherwise; the cache returns the same object for the same seq and
  recomputes after a new `graph.indexed`.
- `tests/test_server.py`: `/` serves the new UI and **does not** reference
  `force-graph.min.js`; `/static/app.js` is served.
- The §0A tests.

## §5 Gates and measurements

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

Measure on the real repository (read-only): index it, then time `/api/view?level=packages` and
`/api/view?level=files` through `TestClient` (or `curl` against a running `synapse serve
--no-watch`), first call and second (cached) call. Report the four numbers and the node and
link counts of both views.

## §6 Report

Write `handoffs/S03/S03_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. Measurements (§5).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
