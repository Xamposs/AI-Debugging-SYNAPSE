"""MCP server: SYNAPSE's read-only answers for a coding agent (ADR-001 D8).

Every tool answers one question an agent asks before it starts editing: what is failing,
where, which function is most likely wrong, what does that code look like, what does a
change affect and which tests should I run. All tools are read-only, except
``synapse_run_tests``, which runs the target's own tests and writes their artifacts to the
state directory, never into the target.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from encomm_synapse.analysis import current_test_state, select_tests, suspects
from encomm_synapse.model import Node
from encomm_synapse.paths import db_path
from encomm_synapse.runner.run import RUN_BUSY, RunBusyError, TestRunner
from encomm_synapse.store import Store

MAX_SNIPPET_LINES = 120
SIGNAL_KINDS = frozenset({"calls", "references", "http"})

INSTRUCTIONS = """\
SYNAPSE observes one repository and knows what is failing right now, where the failure
travelled through the code, which symbols a change affects and which tests cover them.
Nothing here writes to the repository; every answer is a JSON object.

Work through this workflow before you edit:

1. `synapse_failures` — the tests that are failing now, with the failing location
   (`path:start-end`) and the failure path from the test to the failing point.
2. `synapse_suspects` — code ranked by Ochiai, then failure-path proximity. Start with rank 1.
3. `synapse_node` on a suspect — the source, its location and its direct callers/callees.
   Use `synapse_callers` / `synapse_callees` with `depth` to walk further.
4. Edit the code.
5. `synapse_affected_tests` with the ids you changed, then `synapse_run_tests` with that
   selection, so only the affected tests run. Call `synapse_failures` again afterwards.
6. `synapse_status` and `synapse_recent_changes` tell you what the index saw and what
   changed while you were working.

Node ids look like `calc/core.py::add_all` (file::qualname) or `calc/core.py` for a file.
"""


def location_of(node: Node) -> str:
    """Return the ``<path>:<start_line>-<end_line>`` location of ``node``."""
    return f"{node.path}:{node.start_line}-{node.end_line}"


def _snippet(root: Path, node: Node) -> str:
    """Return at most ``MAX_SNIPPET_LINES`` source lines of ``node``, or an empty string."""
    try:
        data = (root / node.path).read_bytes()
    except OSError:
        return ""
    lines = data.decode("utf-8", "replace").splitlines()
    start = max(1, node.start_line)
    end = min(node.end_line, start + MAX_SNIPPET_LINES - 1)
    return "\n".join(lines[start - 1 : end])


def _neighbours(store: Store, node_id: str) -> tuple[list[str], list[str]]:
    """Return the sorted direct callers and callees of ``node_id``."""
    callers: set[str] = set()
    callees: set[str] = set()
    for edge in store.edges_of(node_id):
        if edge.kind not in SIGNAL_KINDS:
            continue
        if edge.dst == node_id:
            callers.add(edge.src)
        if edge.src == node_id:
            callees.add(edge.dst)
    return sorted(callers), sorted(callees)


def _reaching(store: Store, node_id: str, depth: int, backwards: bool) -> list[str]:
    """Return every node that reaches ``node_id`` (or that it reaches) within ``depth``."""
    steps = depth
    seen: set[str] = set()
    frontier: set[str] = {node_id}
    for _step in range(steps):
        following: set[str] = set()
        for current in frontier:
            for edge in store.edges_of(current):
                if edge.kind not in SIGNAL_KINDS:
                    continue
                if backwards and edge.dst == current:
                    following.add(edge.src)
                elif not backwards and edge.src == current:
                    following.add(edge.dst)
        following -= seen
        following.discard(node_id)
        if not following:
            break
        seen |= following
        frontier = following
    return sorted(seen)


def _status(root: Path, state_dir: Path) -> dict[str, Any]:
    """Build the payload of ``synapse_status``."""
    with Store(db_path(state_dir)) as store:
        files = store.count_files()
        nodes = store.count_nodes()
        coverage_tests, coverage_nodes = store.coverage_counts()
        finished = store.latest_event("test.run.finished")
        indexed = store.latest_event("graph.indexed")
    tests_now = current_test_state(state_dir)
    return {
        "project": root.name,
        "root": str(root),
        "files": files,
        "symbols": max(0, nodes - files),
        "failing": tests_now.failing,
        "known_tests": tests_now.known_tests,
        "coverage_tests": coverage_tests,
        "coverage_nodes": coverage_nodes,
        "last_run": finished.payload if finished is not None else None,
        "indexed_at": indexed.ts if indexed is not None else None,
    }


def _failures(state_dir: Path) -> dict[str, Any]:
    """Build the payload of ``synapse_failures``."""
    tests_now = current_test_state(state_dir)
    with Store(db_path(state_dir)) as store:
        by_id = {node.id: node for node in store.nodes()}
    failures: list[dict[str, Any]] = []
    for payload in tests_now.failures:
        path = [item for item in payload.get("failure_path") or [] if isinstance(item, str)]
        failing = by_id.get(path[-1]) if path else None
        failures.append(
            {
                "test_id": payload.get("test_id"),
                "status": payload.get("status"),
                "message": payload.get("message"),
                "failure_path": path,
                "frames": payload.get("frames") or [],
                "location": location_of(failing) if failing is not None else None,
            }
        )
    return {"failures": failures}


def _suspects(state_dir: Path, limit: int) -> dict[str, Any]:
    """Build the payload of ``synapse_suspects``."""
    if limit < 0:
        return {"error": "limit must be non-negative"}
    ranked = suspects(state_dir, limit=limit)
    with Store(db_path(state_dir)) as store:
        by_id = {node.id: node for node in store.nodes()}
    entries: list[dict[str, Any]] = []
    for suspect in ranked:
        node = by_id.get(suspect.node_id)
        entries.append(
            {
                "node_id": suspect.node_id,
                "score": suspect.score,
                "proximity": suspect.proximity,
                "failed": suspect.failed,
                "passed": suspect.passed,
                "location": location_of(node) if node is not None else None,
            }
        )
    return {"suspects": entries}


def _node(root: Path, state_dir: Path, node_id: str) -> dict[str, Any]:
    """Build the payload of ``synapse_node``."""
    with Store(db_path(state_dir)) as store:
        node = store.node(node_id)
        if node is None:
            return {"error": f"unknown node: {node_id}"}
        callers, callees = _neighbours(store, node_id)
    return {
        "node": node.model_dump(),
        "location": location_of(node),
        "snippet": _snippet(root, node),
        "callers": callers,
        "callees": callees,
    }


def _related(
    state_dir: Path, node_id: str, depth: int, key: str, backwards: bool
) -> dict[str, Any]:
    """Build the payload of ``synapse_callers`` or ``synapse_callees``."""
    if depth < 1:
        return {"error": "depth must be at least 1"}
    with Store(db_path(state_dir)) as store:
        if store.node(node_id) is None:
            return {"error": f"unknown node: {node_id}"}
        related = _reaching(store, node_id, depth, backwards)
    return {"node_id": node_id, key: related}


def _recent_changes(state_dir: Path, minutes: int) -> dict[str, Any]:
    """Build the payload of ``synapse_recent_changes``, newest first."""
    if minutes < 0:
        return {"error": "minutes must be non-negative"}
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
    with Store(db_path(state_dir)) as store:
        events = store.events_since(0)
    changes: list[dict[str, Any]] = []
    for event in events:
        if event.type != "node.changed":
            continue
        try:
            stamp = datetime.fromisoformat(event.ts)
        except ValueError:
            continue
        if stamp < cutoff:
            continue
        entries = event.payload.get("changes")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            changes.append({"ts": event.ts, "id": entry.get("id"), "change": entry.get("change")})
    changes.reverse()
    return {"changes": changes}


def _affected_tests(state_dir: Path, node_ids: list[str]) -> dict[str, Any]:
    """Build the payload of ``synapse_affected_tests``."""
    selection = select_tests(state_dir, [str(node_id) for node_id in node_ids])
    return {"test_ids": selection.test_ids, "source": selection.source}


def _run_tests(root: Path, state_dir: Path, selection: list[str] | None) -> dict[str, Any]:
    """Build the payload of ``synapse_run_tests``."""
    if selection == []:
        return {"error": "selection must contain at least one test; omit it to run all tests"}
    chosen = [str(test_id) for test_id in selection] if selection is not None else None
    try:
        summary = TestRunner(root, state_dir).run(trigger="agent", selection=chosen)
    except RunBusyError:
        return {"error": RUN_BUSY}
    return {
        "run_id": summary.run_id,
        "totals": summary.totals,
        "traced": summary.traced,
        "error": summary.error,
        "failures": _failures(state_dir)["failures"],
    }


def create_mcp_server(root: Path, state_dir: Path, *, enable_gate: bool = False) -> MCPServer[Any]:
    """Build the MCP server that answers questions about ``root`` from ``state_dir``."""
    target = root.resolve()
    server: MCPServer[Any] = MCPServer("synapse", instructions=INSTRUCTIONS)

    @server.tool()
    def synapse_status() -> dict[str, Any]:
        """Check what SYNAPSE sees for this project before you ask anything else.

        Returns files, symbols, the number of failing and known tests, how many tests and
        nodes have coverage, the newest finished run and when the graph was last indexed.
        """
        return _status(target, state_dir)

    @server.tool()
    def synapse_failures() -> dict[str, Any]:
        """List the tests that are failing right now — start here when something is red.

        Each failure has its test id, status, message, the stack frames, the failure path
        through the graph (test -> ... -> failing symbol) and the location
        (`path:start-end`) of the failing point.
        """
        return _failures(state_dir)

    @server.tool()
    def synapse_suspects(limit: int = 10) -> dict[str, Any]:
        """Rank code by Ochiai score, breaking ties by proximity to the failing point.

        Use it after `synapse_failures`: the first entries are the best places to look.
        Each suspect carries its node id, score, proximity, test counts and location.
        """
        return _suspects(state_dir, limit)

    @server.tool()
    def synapse_node(node_id: str) -> dict[str, Any]:
        """Read one symbol: its metadata, source snippet, location and direct neighbours.

        `node_id` is a graph id such as `calc/core.py::add_all`. The snippet is at most
        120 lines. `callers` and `callees` are sorted direct neighbours over calls and
        references. An unknown id returns `{"error": "unknown node: <id>"}`.
        """
        return _node(target, state_dir, node_id)

    @server.tool()
    def synapse_callers(node_id: str, depth: int = 1) -> dict[str, Any]:
        """Find every symbol that (transitively) calls `node_id`, up to `depth` steps back.

        Use it to judge the blast radius of a change or to reach the entry point of a
        failing path. Returns the sorted node ids.
        """
        return _related(state_dir, node_id, depth, "callers", True)

    @server.tool()
    def synapse_callees(node_id: str, depth: int = 1) -> dict[str, Any]:
        """Find every symbol `node_id` (transitively) calls, up to `depth` steps forward.

        Use it to see where a suspect leads before you change it. Returns sorted node ids.
        """
        return _related(state_dir, node_id, depth, "callees", False)

    @server.tool()
    def synapse_recent_changes(minutes: int = 30) -> dict[str, Any]:
        """Show which nodes the file watcher saw change in the last `minutes`, newest first.

        Use it before editing to learn what changed just before the failures appeared.
        Returns `{changes: [{ts, id, change}]}` where change is added, modified or removed.
        """
        return _recent_changes(state_dir, minutes)

    @server.tool()
    def synapse_affected_tests(node_ids: list[str]) -> dict[str, Any]:
        """Say which tests cover the nodes you are about to change, so you run only those.

        Pass the node ids you edited. `source` is `coverage`, `static`, `mixed` or `none`
        and tells you how the selection was derived.
        """
        return _affected_tests(state_dir, node_ids)

    @server.tool()
    def synapse_run_tests(selection: list[str] | None = None) -> dict[str, Any]:
        """Run the target's tests (all of them, or only `selection`) and report the result.

        The run is synchronous and writes its artifacts to the SYNAPSE state directory,
        never into the repository. Returns the run id, totals, whether coverage was traced,
        any run error, and the current failures afterwards. If another process is running
        this project's tests the answer is `{"error": "a test run is already active for
        this project"}`. An empty selection is rejected; selected runs require the pytest
        adapter. Omit selection to run the full suite.
        """
        return _run_tests(target, state_dir, selection)

    def synapse_diagnose(mode: str | None = None) -> dict[str, Any]:
        """Run diagnosis and return its result and winning patch, if any."""
        from encomm_synapse.diagnosis.consensus import diagnose
        from encomm_synapse.llm.config import load_config, redact, secrets
        from encomm_synapse.llm.project_ai import resolve_project_ai

        try:
            config, _ = resolve_project_ai(load_config(), state_dir)
        except (OSError, ValueError):
            return {"error": "invalid LLM configuration"}
        try:
            result = diagnose(target, state_dir, config, mode=mode)
            patch = (
                Path(result["patch_path"]).read_bytes().decode("utf-8")
                if result["patch_path"]
                else ""
            )
            return {"result": result, "patch": patch}
        except (OSError, RuntimeError, ValueError) as exc:
            return {"error": redact(str(exc), secrets(config))}

    def synapse_diagnosis() -> dict[str, Any]:
        """Return the latest completed diagnosis for this project."""
        from encomm_synapse.server.diagnosis import DiagnosisService

        results = DiagnosisService(target, state_dir).results()
        return results[0] if results else {"error": "no diagnosis"}

    # Preserve the original read-only tool inventory when no model is configured.
    from encomm_synapse.llm.config import load_config
    from encomm_synapse.llm.project_ai import resolve_project_ai

    try:
        configured = resolve_project_ai(load_config(), state_dir)[0].roles.a is not None
    except (OSError, ValueError):
        configured = False
    if configured:
        server.tool()(synapse_diagnose)
        server.tool()(synapse_diagnosis)

    if enable_gate:

        @server.tool()
        def synapse_isolate(problem_id: str) -> dict[str, Any]:
            """Replay a regression's changed hunks in an isolated work copy."""
            from encomm_synapse.isolate import isolate
            from encomm_synapse.llm.config import load_config, redact, secrets

            try:
                return isolate(target, state_dir, problem_id)
            except (OSError, RuntimeError, ValueError) as exc:
                try:
                    return {"error": redact(str(exc), secrets(load_config()))}
                except (OSError, ValueError):
                    return {"error": "isolation could not complete"}

        @server.tool()
        def synapse_untested() -> dict[str, Any]:
            """List changed functions and methods that no known test reaches."""
            from encomm_synapse.analysis import untested_changes

            return {"nodes": untested_changes(state_dir)}

        @server.tool()
        def synapse_runtime_errors() -> dict[str, Any]:
            """List grouped runtime errors and their mapped stack frames."""
            from encomm_synapse.live.runtime import errors

            return {"errors": errors(state_dir)}

        @server.tool()
        def synapse_diagnostics(path: str | None = None) -> dict[str, Any]:
            """List current static diagnostics, optionally filtered by relative file path."""
            from encomm_synapse.checks.runner import current

            return {"diagnostics": current(state_dir, path)}

        @server.tool()
        def synapse_check(since_seq: int | None = None) -> dict[str, Any]:
            """Check the tests affected by changes since a sequence or the last check."""
            from encomm_synapse.check import check

            return check(target, state_dir, since_seq)

        @server.tool()
        def synapse_problems() -> dict[str, Any]:
            """List current non-flaky problems and their culprit changes."""
            from encomm_synapse.problems import problems

            return {"problems": problems(state_dir, target)}

    return server
