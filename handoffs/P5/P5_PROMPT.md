# P5 — more signals: static checks, cross-language edges, runtime errors

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. P4 (triage, problems, timeline, agent gate) is done. An
independent reviewer re-verifies everything, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, `handoffs/P4/P4_REPORT.md`,
`graph/`, `runner/adapters.py` (`resolve_tool`, fake-tool test pattern), `triage.py` and the
problems code from P4, `analysis.py`, `live/watcher.py`, `server/`, `web/app.js`, `mcp_server.py`.

**Why.** Tests are one signal. Three more make SYNAPSE see problems earlier and wider:
(1) type checkers, compilers and linters find errors before any test runs; (2) real projects mix
languages, and a JavaScript frontend calling a Python endpoint is one path that today is cut in two;
(3) many bugs show up only while the application runs, in its logs, where no test exists.

Do the sections in order; finish each (with tests, green gates) before the next. If you run out of
time, the report says which sections are complete.

## Rules

- No git writes. Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`,
  `.gitignore`, `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report). New test data under `tests/data/` or `tmp_path`.
- No new dependencies. External tools only through `resolve_tool`; tests use fake tools. The suite
  must pass on a machine without any of the checkers installed.
- **The target stays read-only**: every checker's cache or output is redirected to the state
  directory (listed per tool below); a test per checker proves the target snapshot is unchanged.
- Events append-only; existing acceptance tests unchanged; no `skip`, `xfail`, `noqa`,
  `type: ignore`; LF. Do not stop for ambiguity; list choices in the report. If two requirements
  truly conflict, stop and report it, as the P4 attempt correctly did.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P4: triage, problems, timeline, agent gate`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Static checks (`checks/`)

A checker is detected when its tool is found **and** the project is configured for it:

| Checker | Detected when | Command (cache redirected) | Output parsed |
|---|---|---|---|
| ruff | `ruff.toml`, `.ruff.toml` or `[tool.ruff]` in `pyproject.toml` | `ruff check --output-format json --cache-dir {state}/ruff-cache .` | JSON |
| mypy | `mypy.ini`, `.mypy.ini`, `[tool.mypy]` or `setup.cfg [mypy]` | `{python} -m mypy --cache-dir {state}/mypy-cache --output json <configured files or .>` (fallback: text `path:line:col: error: msg  [code]`) | JSON lines / text |
| pyright | `pyrightconfig.json` or `[tool.pyright]` | `pyright --outputjson` | JSON |
| tsc | `tsconfig.json` | `npx tsc --noEmit --pretty false --incremental --tsBuildInfoFile {state}/tsbuildinfo` | `file(line,col): error TSnnnn: msg` |
| eslint | an eslint config file | `npx eslint -f json .` (no `--cache`) | JSON |
| cargo-check | `Cargo.toml` | `cargo check --message-format json` with `CARGO_TARGET_DIR={state}/cargo-target` | JSON messages with spans |
| go-vet | `go.mod` | `go vet ./...` | `path:line:col: msg` |
| javac (maven/gradle) | as the P2A adapters | `mvn -B -q compile` / `gradle compileJava` in the shadow copy | `[ERROR] /path/X.java:[l,c] msg` / `X.java:l: error: msg` |
| dotnet-build | as the P2A adapter | `dotnet build --artifacts-path {state}/dotnet` | `path(l,c): error|warning CSnnnn: msg` |
| c/c++ build | as the ctest adapter | the cmake build step in `{state}/cmake-build` | `path:l:c: error|warning: msg` |

- `checks.json` in the state directory: enable/disable per checker, and custom checkers
  `{name, command, regex}` where the regex has named groups `path`, `line`, `col` (optional),
  `severity` (optional), `code` (optional), `message`.
- Runs after the watcher settles (with the affected tests, never concurrently with them), with a
  timeout per checker (default 120 s), plus a full run on start. Paths are mapped back from the
  shadow copy as in P2A.
- Table `diagnostics(run_seq, checker, path, line, col, severity, code, message, node_id)`; node by
  innermost line range, else the file node. Event `checks.finished` with per checker the counts and
  the **new** and **fixed** diagnostics compared with the previous run of that checker (identity:
  checker, path, code, message, with line ignored so moving code does not look new).
- Problems (P4): a new error-severity diagnostic becomes a problem of kind `static_error`, with the
  culprit changes found exactly as for regressions (changes before the run where it first appeared,
  on that node or its file). Warnings are shown, never problems.
- UI: nodes with errors get an orange ring, warnings a yellow dot; a "Checks" tab in the side panel
  lists diagnostics grouped by node (click → focus); the legend gains both.
- `synapse check` (P4) reports `broken` when there are new static errors too, and lists them.
  MCP `synapse_diagnostics(path: str | None)`.
- Doctor lists detected checkers and whether their tool is found.

## §2 Cross-language edges (`graph/http_links.py`)

- **Routes** (handlers): Python FastAPI / Starlette (`@app.get("/x")`, `@router.post(...)`, with
  `APIRouter(prefix="...")` in the same file and `include_router(router, prefix="...")` with literal
  prefixes anywhere), Flask (`@app.route("/x", methods=[...])`, `@bp.get`), Django
  (`path("x/<int:id>/", view)`), Express (`app.get('/x', handler)`, `router.post(...)`), Spring
  (`@GetMapping`, `@PostMapping`, `@RequestMapping` on class + method), ASP.NET (`[HttpGet("x")]`,
  `[Route]`, `MapGet("/x", ...)`), Go (`http.HandleFunc`, `mux.HandleFunc`, gin/echo `r.GET`).
  The handler node is the decorated function, or the named function passed as handler.
- **Calls** (clients): JS/TS `fetch(...)`, `axios.get|post|...`, `axios({url, method})`,
  `$.ajax`/`$.get`; Python `requests.*`, `httpx.*`; with string literals, template literals
  (`${...}` → one parameter segment) and string concatenation of a literal prefix.
- **Matching**: normalise both sides (strip scheme and host, query string; `{id}`, `:id`, `<int:id>`,
  `${...}` → one parameter segment; trailing slash ignored); method must match when both sides know
  it. Confidence 0.9 exact, 0.7 with parameters, 0.4 suffix-only (client path ends with the route
  path). Ambiguous matches keep every candidate with confidence divided by their count.
- New edge kind `http` (caller node → handler node). It counts as a call for affected-test
  selection (changing a Python handler selects the JavaScript tests that reach it), for failure-path
  proximity and for the static reachability used by P4 culprits. Routes without callers and calls
  without routes are listed at `GET /api/http` ("unmatched").
- UI: `http` edges drawn in a distinct dashed teal style, legend "crosses languages / HTTP"; the
  symbol panel of a handler lists its callers and of a caller its handler.
- Re-computed for changed files on each watcher pass, from the parsed trees (tree-sitter queries or
  regular expressions over the call nodes the indexer already finds; choose per language and state
  the choice in the report).

## §3 Runtime errors (`live/runtime.py`)

- Sources, configured per project in `runtime.json` in the state directory (and in the project page
  settings): log files to follow (any path), and/or a command SYNAPSE starts for the user
  (`synapse run <path> -- <command...>`: runs it with the target as working directory, output
  captured to `{state}/runtime/<run>.log` and echoed; the user's application is the user's code,
  as in the ADR isolation boundary).
- Follower: polling (Windows-safe), handles truncation and rotation, starts at the end of existing
  files.
- Extract stack traces per language with the existing frame extractors plus block detection:
  Python `Traceback (most recent call last):` blocks, JavaScript `Error...` followed by `    at ...`
  lines, Java `Exception in thread` / `Caused by:` with `at` lines, Go `panic:` + `goroutine` blocks,
  Rust `panicked at`, .NET `   at X in path:line N`.
- **Signature** = exception type + the top three frames inside the repository (path + node, not line
  numbers). First occurrence → event `runtime.error` (signature, message, frames, mapped nodes, log
  excerpt of ±20 lines); repeats → counter, at most one `runtime.error.repeat` event per signature
  per minute.
- Map frames to nodes → a runtime path on the map (magenta, legend "runtime error").
- Problems (P4): kind `runtime`, with occurrences, first/last seen, and culprit changes = the
  changes in the 30 minutes before first seen on nodes of the trace. Diagnosis accepts runtime
  problems: the context has the trace and the log excerpt; verification can only report
  `unverified` unless tests reach the root node (then those tests are run as usual).
- MCP `synapse_runtime_errors()`; `synapse check` lists runtime errors first seen since `--since`.

## §4 Tests

Per section, with fake tools and fixtures in `tmp_path`: every checker's parser on captured-format
samples; detection rules; the cache redirection and the unchanged-target snapshot per checker;
new/fixed diffing with moved lines; `static_error` problems with a culprit; `synapse check` broken by
a new type error. Route and call extraction for each listed framework, normalisation and matching
(exact, parameter, suffix, ambiguous), selection of a JS test after a Python handler change through
an `http` edge. Log following with truncation and rotation, trace extraction per language, signature
grouping and throttling, runtime problems with culprits, `synapse run` capturing output.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Manual check (real repository read-only; `git status --short` before and after identical)

1. `synapse doctor "C:\Users\xampos\Desktop\Encomm-Kalhas"`: the detected checkers.
2. Index Encomm-Kalhas and report the number of `http` edges, 10 example edges (caller → handler,
   confidence), and the number of unmatched routes and calls.
3. Run the static checks once on Encomm-Kalhas and report the counts per checker and the time.
4. On a temporary copy of `tests/fixtures/py_failing`: start `synapse run` with a small script that
   calls `calc.api.total([1, -2])` in a loop and logs the exception; show the `runtime.error` event,
   its problem and that repeats are throttled.

## §7 Report

Write `handoffs/P5/P5_REPORT.md` and print the same text: status per section, preflight, files, the
last line of each gate, the manual check, choices, what did not work.
