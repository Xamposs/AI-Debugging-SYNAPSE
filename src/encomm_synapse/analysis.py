"""Affected-test selection and Ochiai suspiciousness over the test × node matrix."""

from __future__ import annotations

import json
import math
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from encomm_synapse.model import Edge, Node
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

SelectionSource = Literal["coverage", "static", "mixed", "none"]
FAILING_STATUSES = frozenset({"failed", "error"})
SIGNAL_KINDS = frozenset({"calls", "references", "http"})
MAX_STATIC_STEPS = 6
SCORE_DIGITS = 6


@dataclass(frozen=True)
class Selection:
    """The tests affected by a set of changed nodes."""

    test_ids: list[str]
    source: SelectionSource


@dataclass(frozen=True)
class Suspect:
    """One node ranked by Ochiai score and failure-path proximity."""

    node_id: str
    score: float
    failed: int
    passed: int
    proximity: float


@dataclass(frozen=True)
class TestState:
    """The current test state of a project: its failures and how many tests are known."""

    failures: list[dict[str, Any]]
    known_tests: int

    @property
    def failing(self) -> int:
        """Return the number of tests whose latest status is ``failed`` or ``error``."""
        return len(self.failures)


def to_graph_test_id(node_id: str) -> str:
    """Turn a pytest node id into the graph's test identity.

    ``tests/test_x.py::TestA::test_b[1]`` becomes ``tests/test_x.py::TestA.test_b``.
    """
    base = node_id.split("[", 1)[0]
    head, separator, rest = base.partition("::")
    if not separator:
        return base
    return f"{head}::{rest.replace('::', '.')}"


def to_pytest_node_id(test_id: str) -> str:
    """Turn a graph test identity back into a pytest node id."""
    head, separator, rest = test_id.partition("::")
    if not separator:
        return test_id
    return f"{head}::{rest.replace('.', '::')}"


def _is_test_path(path: str) -> bool:
    pure = PurePosixPath(path)
    if pure.name.startswith("test_") and pure.suffix == ".py":
        return True
    if pure.stem.endswith("_test") and pure.suffix == ".py":
        return True
    return any(part in ("tests", "test") for part in pure.parts[:-1])


def is_test_node(node: Node) -> bool:
    """Recognize test functions and methods using each language's test conventions."""
    if node.kind not in ("function", "method"):
        return False
    path = PurePosixPath(node.path)
    parts, name = path.parts, path.name
    if path.suffix in {".py", ".pyi"}:
        return node.name.startswith("test") and _is_test_path(node.path)
    if path.suffix in {".java", ".kt"}:
        return "src/test/" in node.path or name.endswith(("Test.java", "Tests.java", "Test.kt"))
    if path.suffix == ".go":
        return name.endswith("_test.go") and node.name.startswith("Test")
    if path.suffix == ".rs":
        return "tests" in parts[:-1] or node.name.startswith("test_")
    if path.suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
        return "__tests__" in parts[:-1] or ".test." in name or ".spec." in name
    if path.suffix == ".rb":
        return name.endswith(("_spec.rb", "_test.rb")) or name.startswith("test_")
    if path.suffix in {".c", ".cc", ".cpp", ".h", ".hpp"}:
        return any(part in {"test", "tests"} for part in parts[:-1])
    if path.suffix == ".cs":
        return name.endswith("Tests.cs") or "tests" in (part.lower() for part in parts[:-1])
    return False


def _test_ids(nodes: list[Node]) -> set[str]:
    return {node.id for node in nodes if is_test_node(node)}


def _callers(edges: list[Edge]) -> dict[str, set[str]]:
    callers: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        if edge.kind in SIGNAL_KINDS:
            callers[edge.dst].add(edge.src)
    return callers


def _static_selection(changed: set[str], tests: set[str], callers: dict[str, set[str]]) -> set[str]:
    """Walk callers backwards from ``changed`` for at most ``MAX_STATIC_STEPS`` edges."""
    selected: set[str] = set()
    seen: set[str] = set()
    frontier = set(changed)
    for _step in range(MAX_STATIC_STEPS):
        next_frontier: set[str] = set()
        for node_id in frontier:
            for caller in callers.get(node_id, set()):
                if caller in seen or caller in next_frontier:
                    continue
                next_frontier.add(caller)
                if caller in tests:
                    selected.add(caller)
        seen |= frontier
        frontier = next_frontier - tests
        if not frontier:
            break
    return selected


def _http_selection(changed: set[str], tests: set[str], edges: list[Edge]) -> set[str]:
    """Find tests reaching a changed node through at least one HTTP edge."""
    if not any(edge.kind == "http" for edge in edges):
        return set()
    incoming: dict[str, list[Edge]] = defaultdict(list)
    for edge in edges:
        if edge.kind in SIGNAL_KINDS:
            incoming[edge.dst].append(edge)
    frontier = {(node, False) for node in changed}
    seen = set(frontier)
    selected: set[str] = set()
    for _ in range(MAX_STATIC_STEPS):
        following: set[tuple[str, bool]] = set()
        for node, crossed in frontier:
            for edge in incoming[node]:
                candidate = (edge.src, crossed or edge.kind == "http")
                if candidate in seen:
                    continue
                following.add(candidate)
                if candidate[1] and candidate[0] in tests:
                    selected.add(candidate[0])
        seen.update(following)
        frontier = following
    return selected


def select_tests(state_dir: Path, changed: list[str]) -> Selection:
    """Return the tests affected by ``changed`` node ids."""
    with Store(db_path(state_dir)) as store:
        nodes = store.nodes()
        edges = store.edges()
        coverage = store.coverage_by_node()

    tests = _test_ids(nodes)
    known = {node.id for node in nodes}
    changed_set = {node_id for node_id in changed if node_id in known}
    by_coverage: set[str] = set()
    by_static: set[str] = set()

    has_coverage = bool(coverage)
    changed_tests = changed_set & tests
    target = by_coverage if has_coverage else by_static
    target |= changed_tests

    callers = _callers(edges)
    static_targets: set[str] = set()
    for node_id in sorted(changed_set - tests):
        covering = coverage.get(node_id)
        if covering:
            by_coverage |= covering
        else:
            static_targets.add(node_id)
    by_static |= _static_selection(static_targets, tests, callers)
    by_static |= _http_selection(changed_set - tests, tests, edges)

    if by_coverage and by_static:
        source: SelectionSource = "mixed"
    elif by_coverage:
        source = "coverage"
    elif by_static:
        source = "static"
    else:
        source = "none"
    return Selection(test_ids=sorted(by_coverage | by_static), source=source)


def untested_changes(state_dir: Path) -> list[dict[str, str]]:
    """Return changed functions not covered or reached by any test within six edges."""
    with Store(db_path(state_dir)) as store:
        nodes = store.nodes()
        edges = store.edges()
        coverage = store.coverage_by_node()
        events = store.events_since(0)
    changed: set[str] = set()
    for event in events:
        if event.type != "node.changed":
            continue
        for item in event.payload.get("changes", []):
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            if item.get("change") == "removed":
                changed.discard(item["id"])
            else:
                changed.add(item["id"])
    by_id = {node.id: node for node in nodes}
    known_test_paths = {node.path for node in nodes if is_test_node(node)}
    outgoing: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        if edge.kind in SIGNAL_KINDS:
            outgoing[edge.src].add(edge.dst)
    reached = _test_ids(nodes)
    frontier = set(reached)
    for _ in range(MAX_STATIC_STEPS):
        following = {
            target for source in frontier for target in outgoing.get(source, set())
        } - reached
        reached.update(following)
        frontier = following
        if not frontier:
            break
    return [
        {"id": node.id, "path": node.path, "kind": node.kind}
        for node in sorted(
            (by_id[item] for item in changed if item in by_id), key=lambda item: item.id
        )
        if node.kind in {"function", "method"}
        and not is_test_node(node)
        and not any(
            test_id.partition("::")[0] in known_test_paths
            for test_id in coverage.get(node.id, set())
        )
        and node.id not in reached
    ]


def current_test_state(state_dir: Path) -> TestState:
    """Return the current failures and known tests, ignoring tests whose file was deleted.

    A partial run only rewrites the statuses of the tests it ran, so the failures come
    from the stored per-test state, never from the last run alone.
    """
    with Store(db_path(state_dir)) as store:
        nodes = store.nodes()
        statuses = store.test_statuses()
        details = store.test_details()

    files = {node.path for node in nodes if node.kind == "file"}
    known = sorted(test_id for test_id in statuses if test_id.partition("::")[0] in files)
    failures: list[dict[str, Any]] = []
    for test_id in known:
        status = statuses[test_id]
        if status not in FAILING_STATUSES:
            continue
        failures.append(_failure_payload(test_id, status, details.get(test_id)))
    return TestState(failures=failures, known_tests=len(known))


def _failure_payload(test_id: str, status: str, stored: str | None) -> dict[str, Any]:
    """Return the stored ``test.result`` payload of one test, filled in when missing."""
    payload: dict[str, Any] = {}
    if stored is not None:
        try:
            parsed = json.loads(stored)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed
    payload.setdefault("test_id", test_id)
    payload.setdefault("status", status)
    payload.setdefault("message", None)
    payload.setdefault("frames", [])
    payload.setdefault("failure_path", [])
    return payload


def suspect_scores(state_dir: Path) -> dict[str, float]:
    """Return every node with a positive Ochiai score."""
    return {suspect.node_id: suspect.score for suspect in suspects(state_dir, limit=10**9)}


def failure_proximities(failures: list[dict[str, Any]]) -> dict[str, float]:
    """Return each path node's maximum rounded proximity to a failing point."""
    proximity: dict[str, float] = {}
    for failure in failures:
        path = failure.get("failure_path")
        if not isinstance(path, list):
            continue
        for distance, node_id in enumerate(reversed(path)):
            if isinstance(node_id, str):
                value = round(1 / (1 + distance), SCORE_DIGITS)
                proximity[node_id] = max(proximity.get(node_id, 0.0), value)
    return proximity


def _http_proximities(proximity: dict[str, float], edges: list[Edge]) -> dict[str, float]:
    """Extend failure proximity backward across HTTP and ordinary call edges."""
    if not proximity or not any(edge.kind == "http" for edge in edges):
        return proximity
    incoming: dict[str, list[Edge]] = defaultdict(list)
    for edge in edges:
        if edge.kind in {"calls", "http"}:
            incoming[edge.dst].append(edge)
    pending = deque((node, 1 / value, 0, False) for node, value in proximity.items() if value > 0)
    seen: dict[tuple[str, bool], float] = {}
    while pending:
        node, distance, steps, crossed = pending.popleft()
        key = (node, crossed)
        if distance >= seen.get(key, float("inf")):
            continue
        seen[key] = distance
        score = round(1 / distance, SCORE_DIGITS)
        if crossed:
            proximity[node] = max(score, proximity.get(node, 0.0))
        if steps < MAX_STATIC_STEPS:
            pending.extend(
                (edge.src, distance + 1, steps + 1, crossed or edge.kind == "http")
                for edge in incoming[node]
            )
    return proximity


def combined_key(score: float, proximity: float) -> tuple[float, float]:
    """Return the shared, ascending-quality key for display and benchmark ranks."""
    return score, proximity


def suspects(state_dir: Path, limit: int = 20) -> list[Suspect]:
    """Rank non-test, non-file nodes by Ochiai, then current failure proximity."""
    with Store(db_path(state_dir)) as store:
        nodes = {node.id: node for node in store.nodes()}
        edges = store.edges()
        coverage = store.coverage_by_node()
        statuses = store.test_statuses()

    proximity = _http_proximities(
        failure_proximities(current_test_state(state_dir).failures), edges
    )

    if not coverage:
        path_ranked = [
            Suspect(node_id=node_id, score=0.0, failed=0, passed=0, proximity=value)
            for node_id, value in proximity.items()
            if node_id in nodes
            and nodes[node_id].kind != "file"
            and not is_test_node(nodes[node_id])
        ]
        path_ranked.sort(key=lambda suspect: (-suspect.proximity, suspect.node_id))
        return path_ranked[:limit]

    files = {node.path for node in nodes.values() if node.kind == "file"}
    statuses = {
        test_id: status
        for test_id, status in statuses.items()
        if test_id.partition("::")[0] in files
    }
    failing_total = sum(1 for status in statuses.values() if status in FAILING_STATUSES)
    ranked: list[Suspect] = []
    for node_id, covering in coverage.items():
        node = nodes.get(node_id)
        if node is None or node.kind == "file" or is_test_node(node):
            continue
        failed = sum(1 for test_id in covering if statuses.get(test_id) in FAILING_STATUSES)
        passed = sum(1 for test_id in covering if statuses.get(test_id) == "passed")
        if failed == 0 or failing_total == 0:
            continue
        score = round(failed / math.sqrt(failing_total * (failed + passed)), SCORE_DIGITS)
        if score > 0:
            ranked.append(
                Suspect(
                    node_id=node_id,
                    score=score,
                    failed=failed,
                    passed=passed,
                    proximity=proximity.get(node_id, 0.0),
                )
            )

    def order(suspect: Suspect) -> tuple[float, float, str]:
        score, near = combined_key(suspect.score, suspect.proximity)
        return -score, -near, suspect.node_id

    ranked.sort(key=order)
    return ranked[:limit]
