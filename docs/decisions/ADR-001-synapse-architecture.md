# ADR-001: SYNAPSE architecture

- Status: accepted
- Date: 2026-11-10
- Owner: Charis (ENCOMM)
- Decision-maker and reviewer: Claude

## Context

Coding agents (Codex, Claude Code, Hermes, Cursor) now write most of the code in our
repositories. When something breaks, a human still has to find out where. Existing
code-graph tools (GitNexus, Graphify, Arbor) show the static structure of a codebase; none of
them shows what is happening right now: which code an agent just changed, which tests run,
which fail, which path the failure took through the code, and which node is most likely
responsible.

SYNAPSE is a general-purpose, local developer tool that renders any repository as a live,
Obsidian-like graph and lights it up with those signals while agents and humans work.

It is not part of any product (KALHAS, ENCOMM ERP, Invoice Intelligence). It observes them
from the outside.

## Decisions

### D1. Observe, never modify the target repository

SYNAPSE treats the repository it observes (the *target*) as read-only. All state lives in a
per-target state directory outside the target:

- Windows: `%LOCALAPPDATA%\synapse\<target-id>\`
- other systems: `$XDG_STATE_HOME/synapse/<target-id>/`, default `~/.local/state/synapse/<target-id>/`
- `<target-id>` = first 16 hex characters of SHA-256 of the target's resolved absolute path,
  as a POSIX string.
- `--state-dir` overrides it.

Test runs started by SYNAPSE redirect their artifacts (JUnit XML, coverage data, caches)
into the state directory. A test in the SYNAPSE suite proves that indexing and serving a
fixture creates no file inside it.

### D2. Agent-agnostic by design

SYNAPSE does not integrate with any specific agent. It watches the file system (`watchdog`)
and maps each saved change to graph nodes through line ranges. The same signal appears whether
Codex, Claude Code, Hermes or a human made the edit. Agents can additionally *query* SYNAPSE
through MCP (D8).

### D3. Language-agnostic static graph through tree-sitter tags queries

The static graph is built with `tree-sitter` and `tree-sitter-language-pack`, using the
standard tags queries (`get_tags_query(lang)`) that already exist for most languages:
`@definition.*`, `@reference.call`, `@name`. No hand-written parser per language.

- Language detection: `detect_language_from_path`.
- Tags composition: some grammars extend others. `typescript` and `tsx` use the `javascript`
  tags query followed by their own.
- Supplementary queries, kept in one table, fill known gaps per language when a slice needs
  them. The table may be empty.
- Grammars are downloaded once by `synapse grammars fetch` into the language pack's cache.
  Indexing itself never touches the network.

The static graph is approximate by nature (dynamic dispatch, `getattr`, reflection). Every
`calls` edge carries a `confidence`. The runtime layer (D6) corrects it with observed facts.

### D4. Graph model and stable identities

Node kinds: `file`, `class`, `function`, `method`, `interface`, `module`, `type`, `test`.
Edge kinds: `contains`, `calls` (from `reference.call` / `reference.send`), `references`
(from `reference.class`), `covers` (test → code, runtime), `imports` (later).

Node identity is stable and human-readable:

- file: `<relpath>` (POSIX separators, relative to the target root)
- definition: `<relpath>::<qualname>` where `qualname` joins enclosing definitions with `.`,
  for example `src/app.py::Store.put`.
- a second definition with the same identity in the same file gets the suffix `#2`, `#3`, ...
  in source order.

### D5. Everything is an event; the UI is a function of the event log

Every signal is an append-only event in SQLite with a monotonic `seq`:

`graph.indexed`, `file.changed`, `node.changed`, `test.run.started`, `test.result`,
`test.run.finished`, `failure.trace`, `suspicion.updated`.

The server broadcasts each event over WebSocket. The UI state at any moment is a pure
function of the graph plus the events up to that `seq`. This gives two things for free:
late-joining browsers catch up, and the **timeline** can rewind a whole agent session
("what did the agent change at 14:32 that turned these tests red").

### D6. Tests run outside the agent, results via JUnit XML

SYNAPSE runs the target's tests itself, in the background, through *runner adapters*. All
adapters converge on JUnit XML, which pytest, vitest, jest, `go test` (via gotestsum) and
`cargo nextest` can produce. Failure stack traces are parsed into `(path, line)` frames and
mapped to nodes, which yields the red failure path through the graph.

Per-test coverage (Python first: `coverage.py` dynamic contexts per test) produces `covers`
edges. On top of the test × node matrix:

- **Ochiai** suspiciousness per node, shown as heat;
- **affected-test selection**: on a change, the tests that cover the changed nodes run first,
  the full suite afterwards.

### D7. Visual layer: Obsidian-like force graph in the browser

- `force-graph` 1.52.0 (MIT, by vasturiano), vendored as a single UMD file under
  `src/encomm_synapse/web/vendor/`. No build step, no CDN, works offline.
- Dark theme, nodes sized by degree, colored by state; directional particles on edges carry
  live signals ("neurons"): change pulses, failure paths.
- Semantic zoom: large repositories start at file level and expand on demand.
- Served by FastAPI on `127.0.0.1` only.

### D8. MCP server for agents

`synapse mcp` exposes read-only tools (`suspects`, `failing_path`, `node`, `callers`,
`callees`, `recent_changes`, `test_status`) so an agent asks SYNAPSE where the problem is
before it starts editing.

### D9. Stack and quality gates

Python 3.12 with `uv`, `src/` layout, pydantic v2, FastAPI, SQLite (stdlib `sqlite3`),
`watchdog`, `coverage`, `mcp`. Gates: `pytest`, `ruff check`, `ruff format --check`,
`mypy --strict`. Only MIT, Apache-2.0 or BSD dependencies. Windows is a first-class platform.

## Amendments (2026-11-15, after measurement)

- **D7 replaced.** The force-directed graph froze the browser on a real repository (11 000 nodes,
  32 000 links, live physics) and explained nothing. The map is now aggregated
  (packages → files → symbols), laid out in layers on the server (weighted greedy feedback-arc-set,
  longest path, barycenter sweeps), drawn on a plain Canvas with no physics, and filtered by
  "how much is drawn". `force-graph` stays vendored but unused.
- **Projects hub.** `synapse` opens a local page where any folder can be added; each project has
  its own map at `/p/<id>/`. Host and same-origin checks protect HTTP and WebSocket endpoints
  (cross-site WebSocket hijacking was found and fixed during review).
- **Tests and coverage.** Tests run outside the agent; per-test function coverage comes from a
  small `sys.monitoring` pytest plugin (Python 3.12+, about 6.5 % overhead on the real
  repository), not from `coverage.py`. Only the affected tests run after a change. The UI always
  shows the current known failures, never just the last (possibly partial) run.
- **Call resolution.** Python references are resolved through imports, module aliases and
  `self`/`cls`; builtins and external modules are counted apart. On the real repository the
  unresolved references fell from about 31 000 to about 12 000.
- **Suspect ranking.** Measured on the real repository (`conformance_stockflow`, 37 mutants, 30
  detected): Ochiai alone puts the mutated function in the top 5 for 20/30; Ochiai followed by
  proximity to the failing point does so for 27/30 (top 1: 12/30). The combined key is the
  ranking shown everywhere.

## Phase 2 (2026-11-15)

- **Every language runs its tests.** Runner adapters for jest, Maven, Gradle, Go, Cargo,
  CMake/CTest, RSpec and .NET join pytest and vitest. Toolchains that write into the source tree
  run in a shadow copy or an out-of-source build directory under the state directory. Without
  coverage for a language, suspects come from the failure paths alone.
- **LLM diagnosis with consensus.** Any OpenAI-compatible or Anthropic endpoint, cloud or local,
  configured per user outside every repository. Two models diagnose independently; each proposed
  patch is verified by running the tests in a copy; the models review each other when no patch is
  proven; an arbiter decides a remaining disagreement. Tests outrank opinions. Patches are never
  applied to the target.
- **Isolation boundary (accepted after P2A/P2B review).** SYNAPSE guarantees its own behaviour:
  it writes nothing into the target, redirects every artifact it controls, and sends model requests
  only to configured endpoints. The project's own test and build code (and wrappers such as
  `gradlew`) is the user's code and runs exactly as it would when the user runs the tests by
  hand; SYNAPSE does not sandbox it. LLM patches run only in copies.

- **App, not a native rewrite (2026-11-16).** SYNAPSE opens as an app window (Edge/Chrome
  `--app`) on the existing web UI, started by a Desktop shortcut, with the server in the
  background. No GUI framework is added.
- **Learning is gated by measurement.** Fixed problems become labelled records automatically. A
  learned behaviour (ranking weights, suggestions) is used only when it beats the fixed default on
  the project's own records, and never overrides test evidence.

## Delivered slices

| Slice | Delivered |
| --- | --- |
| S01 | Data model, SQLite store, event log, multi-language indexer (tree-sitter tags), CLI, server |
| S02 | Watcher, per-function change detection, events API, WebSocket |
| S03 | Layered aggregated map, Canvas UI, live pulses |
| S04 | Projects hub, folder browser, relative UI URLs |
| S05 | Test runner adapters, JUnit, failure paths on the map, origin guard |
| S06 | Tracing plugin, coverage, affected-test selection, Ochiai heat |
| S07 | Current failure state, cross-process run lock, MCP server |
| S08 | Import-aware Python call resolution |
| S09 | Mutation benchmark |
| S10 | Combined suspect ranking, covered-only benchmark sampling |
| P2A | Test runners for jest, Maven, Gradle, Go, Cargo, CMake/CTest, RSpec, .NET; shadow copies |
| P2B | LLM providers, diagnosis, two-model consensus with test-verified patches and an arbiter |
| P3/P3B | Exact-text edits, tolerant patch application with hunk search, canonical patches, persistent work copies, `bench --diagnose`, provider presets, local model discovery, `doctor` |
| P4 | Change snapshots and diffs, failure triage, culprit changes, problems, timeline, `synapse check` agent gate |
| P5 | Static checkers, cross-language HTTP edges, runtime errors from logs and `synapse run` |
| P6 | Linux watcher fix, problem grouping, Ruff severity, HTTP wrappers; diagnosis modes single / pair / pair + arbiter / panel; reproduction tests; untested changes |

## Consequences

- One tool works on every repository we own, without touching any of them.
- The static graph alone is approximate; the value comes from combining it with change and
  runtime signals. Localization quality is measured (`synapse bench`), not assumed.
- JUnit and tags queries keep the language list open; coverage-based heat starts with Python
  and is added per language.
