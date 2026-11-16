"""Group non-flaky current failures by their deepest shared cause."""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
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
        for frame in reversed(frames):
            if not isinstance(frame, dict):
                continue
            path, line = frame.get("path"), frame.get("line")
            if not isinstance(path, str) or not isinstance(line, int) or _test_path(path):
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
        elif not frames and changes:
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
        callers = len({edge.src for edge in edges if edge.kind == "calls" and edge.dst == node_id})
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
    output.sort(key=lambda item: (-item["severity"], item["id"]))
    return output
