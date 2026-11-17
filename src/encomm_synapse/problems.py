"""Group non-flaky current failures by their deepest shared cause."""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from encomm_synapse.paths import db_path
from encomm_synapse.store import Store
from encomm_synapse.triage import _test_path, triage_failures

KIND_ORDER = {"regression": 0, "environment": 1, "pre_existing": 2, "new_test": 3}


def problems(state: Path, root: Path | None = None) -> list[dict[str, Any]]:
    """Return deterministically grouped and severity-ranked current problems."""
    failures = triage_failures(state, root)
    with Store(db_path(state)) as store:
        nodes = store.nodes()
        edges = store.edges()
    by_path: dict[str, list[Any]] = defaultdict(list)
    for node in nodes:
        if node.kind != "file":
            by_path[node.path].append(node)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    roots: dict[str, str | None] = {}
    for failure in failures:
        if failure["triage"] == "flaky":
            continue
        frames = failure.get("frames") or []
        node_id: str | None = None
        has_non_test_frame = False
        for frame in reversed(frames):
            if not isinstance(frame, dict):
                continue
            path, line = frame.get("path"), frame.get("line")
            if not isinstance(path, str) or _test_path(path):
                continue
            has_non_test_frame = True
            if not isinstance(line, int):
                continue
            candidates = [
                node for node in by_path[path] if node.start_line <= line <= node.end_line
            ]
            if candidates:
                node_id = max(candidates, key=lambda node: (node.start_line, -node.end_line)).id
                break
        changes = failure.get("culprit_changes") or []
        if node_id:
            key = "node:" + node_id
        elif not has_non_test_frame and changes:
            key = f"change:{changes[0]['seq']}:{changes[0]['id']}"
        else:
            key = "test:" + str(failure["test_id"])
        groups[key].append(failure)
        roots[key] = node_id
    output: list[dict[str, Any]] = []
    for key, tests in groups.items():
        node_id = roots[key]
        kind = min((str(test["triage"]) for test in tests), key=lambda item: KIND_ORDER[item])
        changes = [change for test in tests for change in test.get("culprit_changes", [])]
        changes.sort(
            key=lambda item: (
                not item["on_path"],
                not item["covered"],
                item["distance"] if item["distance"] is not None else 99,
                -item["seq"],
                item["id"],
            )
        )
        if node_id is None and changes:
            node_id = str(changes[0]["id"])
        callers = len(
            {edge.src for edge in edges if edge.kind in {"calls", "http"} and edge.dst == node_id}
        )
        severity = (2 if kind == "regression" else 1) * len(tests) * (1 + math.log2(1 + callers))
        output.append(
            {
                "id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                "kind": kind,
                "tests": tests,
                "root_node": node_id,
                "culprit_change": changes[0] if changes else None,
                "test_suspect": any(test.get("test_suspect") for test in tests),
                "severity": severity,
            }
        )
    from encomm_synapse.checks.runner import current
    from encomm_synapse.live.snapshots import change_diff

    with Store(db_path(state)) as store:
        events = store.events_since(0)
    for diagnostic in current(state):
        if diagnostic["severity"] != "error" or diagnostic["baseline"]:
            continue
        key = "static:" + "|".join(
            str(diagnostic.get(field) or "") for field in ("checker", "path", "code", "message")
        )
        changes = []
        for event in events:
            if event.type != "node.changed" or event.seq >= diagnostic["first_seq"]:
                continue
            for change in event.payload.get("changes", []):
                if (
                    change.get("id") != diagnostic["node_id"]
                    and change.get("path") != diagnostic["path"]
                ):
                    continue
                try:
                    diff = change_diff(state, event.seq, change.get("id"))
                except ValueError:
                    diff = "Diff unavailable."
                changes.append({**change, "seq": event.seq, "ts": event.ts, "diff": diff})
        changes.sort(key=lambda change: -change["seq"])
        output.append(
            {
                "id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                "kind": "static_error",
                "tests": [],
                "root_node": diagnostic["node_id"],
                "diagnostic": diagnostic,
                "culprit_change": changes[0] if changes else None,
                "test_suspect": False,
                "severity": 1.0,
            }
        )
    from encomm_synapse.live.runtime import errors as runtime_errors

    for runtime in runtime_errors(state):
        first_seen = datetime.fromisoformat(runtime["first_seen"])
        trace_nodes = set(runtime["nodes"])
        runtime_changes: list[dict[str, Any]] = []
        for event in events:
            if event.type != "node.changed" or event.seq >= runtime["first_seq"]:
                continue
            stamp = datetime.fromisoformat(event.ts)
            if not first_seen - timedelta(minutes=30) <= stamp <= first_seen:
                continue
            for change in event.payload.get("changes", []):
                if change.get("id") not in trace_nodes:
                    continue
                try:
                    diff = change_diff(state, event.seq, change.get("id"))
                except ValueError:
                    diff = "Diff unavailable."
                runtime_changes.append({**change, "seq": event.seq, "ts": event.ts, "diff": diff})
        runtime_changes.sort(key=lambda item: -item["seq"])
        key = "runtime:" + runtime["signature"]
        output.append(
            {
                "id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                "kind": "runtime",
                "tests": [],
                "root_node": runtime["nodes"][-1] if runtime["nodes"] else None,
                "runtime": runtime,
                "occurrences": runtime["occurrences"],
                "first_seen": runtime["first_seen"],
                "last_seen": runtime["last_seen"],
                "culprit_change": runtime_changes[0] if runtime_changes else None,
                "culprit_changes": runtime_changes,
                "test_suspect": False,
                "severity": 1.0 + math.log2(runtime["occurrences"]),
            }
        )
    from encomm_synapse.isolate import latest_isolation

    for problem in output:
        if problem["kind"] == "regression" and problem["tests"]:
            proof = latest_isolation(state, problem)
            if proof is not None:
                problem["proven_culprit"] = proof
    output.sort(key=lambda item: (-item["severity"], item["id"]))
    return output
