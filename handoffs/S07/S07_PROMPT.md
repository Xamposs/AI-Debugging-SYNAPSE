# S07 — the agent asks SYNAPSE: MCP server, current failure state, run lock

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (D8) and the S06 code
(`analysis.py`, `runner/run.py`, `server/tests.py`, `store.py`, `web/app.js`).

**Goal of this slice:** a coding agent (OpenCode, Codex, Claude Code) connected to SYNAPSE over MCP
can ask *what is failing, where, and which function is most likely wrong*, read the code around
it, see what a change affects, and run exactly the affected tests — before it starts editing.

**In scope:** two S06 review fixes (§0A), a cross-process run lock (§1), the MCP server (§2), the
`synapse mcp` command and agent setup docs (§3), tests.

**Out of scope, do not start:** import-aware call resolution, mutation benchmarks.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s0*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report).
- No new dependencies (`mcp` 2.3.0 is already locked).
- The target stays read-only.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S06: tracing, affected tests, suspect heat; S07 inputs`.
2. `git status --short` → empty.
3. `uv run pytest tests/test_acceptance_s07.py` fails only with
   `ModuleNotFoundError: No module named 'encomm_synapse.mcp_server'`.

## §0A Fixes from the S06 review (do these first)

1. **A partial run hides known failures (important).** The reviewer ran the full suite of
   `py_failing` (1 failure), then changed `average`; auto-run correctly ran only `test_average`,
   which passed — and the UI then showed `✓ 1 PASSED` and `0 failing`, although
   `test_total_rejects_negative_values` still fails; it just was not re-run. With selective runs
   the UI must show the **current known state**, not the last run:
   - store the failure detail with the status: `test_status` gains `detail TEXT` (the
     `test.result` payload as JSON for `failed`/`error`, `NULL` otherwise); schema version 4,
     rebuild on mismatch as before;
   - when computing current failures, ignore test ids whose file is no longer a file node in the
     graph (the test file was deleted);
   - `GET /api/tests/status` gains `failing` (tests whose latest status is `failed` or `error`)
     and `known_tests` (tests with any status);
   - new `GET /api/tests/failures` → the current failures (stored details), sorted by `test_id`.
     `GET /api/tests/results` keeps its S05 meaning (one run);
   - UI: the pill shows the current state (`✗ N failing` when `failing > 0`, otherwise
     `✓ all known passing`), with the last run in small text next to it
     (`last: auto · 1 passed`); the stats row `failing N`, the Failures panel, the failure paths
     and the red tint all use `/api/tests/failures`.
2. **Symbol count.** The stats row and the `ALL` board show `summary.nodes` as symbols, which
   includes files (`py_failing`: 12 instead of 7). Symbols are `nodes - files` everywhere.

## §1 Cross-process run lock

The hub, `synapse serve` and the MCP server may run in different processes on the same project.
Serialize test runs with `state_dir / "tests.lock"`:
- `TestRunner.run` acquires it with an exclusive create (`os.open(..., O_CREAT | O_EXCL)`), writes
  `pid`, `run_id` and the start time, and removes it in `finally`;
- a lock file older than the configured `timeout_s + 60` seconds is stale: replace it;
- if the lock is held, `run` raises `RunBusyError` (new, in `runner/run.py`) without starting a
  process; `POST /api/tests/run` returns **409** (check before starting the background thread
  too), auto-run skips this round and retries after the next change;
- never use `os.kill` to probe a pid (on Windows it terminates the process).

## §2 MCP server (`src/encomm_synapse/mcp_server.py`)

`create_mcp_server(root: Path, state_dir: Path) -> MCPServer`, using the **mcp 2.x** API, which the
reviewer verified with the locked version:

```python
from mcp.server.mcpserver import MCPServer   # mcp 2.x; FastMCP no longer exists

server = MCPServer("synapse", instructions="...")

@server.tool()
def synapse_status() -> dict[str, Any]:
    """Docstring = the description the agent reads."""
    ...

server.run("stdio")                           # for the CLI
# tests call: asyncio.run(server.call_tool(name, args)).structured_content
#             asyncio.run(server.list_tools())  -> Tool objects with .name, .input_schema
```

Every tool returns a JSON object (a `dict`), opens and closes its own `Store`, and never writes to
the target. Errors that are the caller's fault return `{"error": "..."}` instead of raising.
Write the docstrings for an AI agent: say when to use the tool and what comes back. `location` is
`"<path>:<start_line>-<end_line>"` of a node.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `synapse_status` | — | `{project, root, files, symbols, failing, known_tests, coverage_tests, coverage_nodes, last_run, indexed_at}` |
| `synapse_failures` | — | `{failures: [{test_id, status, message, failure_path, frames, location}]}`: the current failures; `location` = location of the last element of `failure_path` (the failing point) or `null` |
| `synapse_suspects` | `limit: int = 10` | `{suspects: [{node_id, score, failed, passed, location}]}` (Ochiai, as `analysis.suspects`) |
| `synapse_node` | `node_id: str` | `{node, location, snippet, callers, callees}`: `snippet` = the node's source lines, at most 120; `callers`/`callees` = direct neighbours over `calls`/`references`, sorted; unknown id → `{"error": "unknown node: <id>"}` |
| `synapse_callers` | `node_id: str, depth: int = 1` | `{node_id, callers}`: every node reaching it within `depth` steps backwards, sorted |
| `synapse_callees` | `node_id: str, depth: int = 1` | `{node_id, callees}`: the same forwards |
| `synapse_recent_changes` | `minutes: int = 30` | `{changes: [{ts, id, change}]}` from `node.changed` events, newest first |
| `synapse_affected_tests` | `node_ids: list[str]` | `{test_ids, source}` (as `analysis.select_tests`) |
| `synapse_run_tests` | `selection: list[str] \| None = None` | runs synchronously with `trigger="agent"`; `{run_id, totals, traced, error, failures}` where `failures` are the **current** failures after the run; lock held → `{"error": "a test run is already active for this project"}` |

The server's `instructions` should tell the agent the workflow: check `synapse_failures` and
`synapse_suspects` first, read the code with `synapse_node`, after editing call
`synapse_affected_tests` and `synapse_run_tests` with that selection.

## §3 CLI and agent setup

- `synapse mcp PATH` and `synapse mcp --project <id>` (from the hub registry): run an incremental
  index first, then `server.run("stdio")`. Nothing may be printed on stdout except the protocol;
  logs go to stderr.
- README section **Use with coding agents**, with these verified formats:
  - OpenCode (`opencode.json`):
    ```json
    { "mcp": { "servers": { "synapse": {
        "type": "local",
        "command": ["synapse", "mcp", "C:\\path\\to\\project"] } } } }
    ```
  - Codex (`~/.codex/config.toml`):
    ```toml
    [mcp_servers.synapse]
    command = "synapse"
    args = ["mcp", "C:\\path\\to\\project"]
    ```
  - Claude Code: `claude mcp add synapse -- synapse mcp C:\path\to\project`
  - a short snippet the owner can paste into a project's `AGENTS.md` describing the workflow.

## §4 Tests

- `tests/test_acceptance_s07.py` (supplied) must pass unchanged.
- `tests/test_mcp.py`: a real stdio session (`mcp.client.stdio.stdio_client` with
  `StdioServerParameters(command=sys.executable, args=["-m", "encomm_synapse", "mcp", <copy>])` and
  `mcp.client.session.ClientSession`) lists the tools and calls `synapse_status`; recent changes
  after a live `node.changed`; `limit` respected; the snippet is capped at 120 lines.
- `tests/test_runner.py`: a stale lock is replaced; `RunBusyError` when held; the lock is removed
  after a run that raised.
- `tests/test_server.py`: `failing`/`known_tests`, `/api/tests/failures` after deleting a failing
  test's file and re-indexing (the failure disappears).

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Manual check on the real repository (read-only)

1. Record `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short`.
2. Start `uv run synapse mcp "C:\Users\xampos\Desktop\Encomm-Kalhas"` from a small stdio client
   script (not the full test suite): list the tools, call `synapse_status`, `synapse_node` on
   `kalhas/application/hashing.py::canonical_json`, and `synapse_callers` on it with depth 2.
   Report the outputs (shorten long lists to their length and first 5 entries).
3. Repeat step 1: the output must be identical.

## §7 Report

Write `handoffs/S07/S07_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. The manual check (§6).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
