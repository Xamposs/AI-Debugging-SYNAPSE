"""Classify current failures using observed history and local change evidence."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from encomm_synapse.analysis import current_test_state, to_graph_test_id
from encomm_synapse.live.snapshots import change_diff
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

# Keep recognizable environment signatures together rather than scattering them through runners.
ENVIRONMENT_PATTERNS: dict[str, tuple[str, ...]] = {
    "common": (
        r"connection refused",
        r"permission denied|PermissionError",
        r"out of memory|MemoryError|cannot allocate memory",
        r"test run timed out|whole run timed out",
        r"(?:command|executable|tool) (?:not found|not available)"
        r"|could not start (?:the test command|\w+)",
    ),
    "python": (r"(?:No module named|cannot import name .*? from)\s+[\"']([^\"']+)[\"']",),
    "java": (r"ClassNotFoundException:\s*([\w.$]+)",),
    "go": (r"cannot find package\s+[\"']?([^\s\"']+)",),
    "native": (r"(?:ld|linker).*cannot find\s+-l([^\s]+)",),
    "filesystem": (r"(?:No such file or directory|FileNotFoundError).*?[\"']([^\"']+)[\"']",),
}


def _test_path(path: str) -> bool:
    pure = PurePosixPath(path)
    lower = pure.name.lower()
    return (
        any(part.lower() in {"test", "tests", "__tests__"} for part in pure.parts[:-1])
        or lower.startswith("test_")
        or "_test." in lower
        or ".test." in lower
        or ".spec." in lower
        or lower.endswith(("test.java", "tests.java", "test.kt", "tests.cs", "_spec.rb"))
    )


def environment_failure(text: str, files: set[str], names: set[str], root: Path | None) -> bool:
    """Recognize environment failures, excluding indexed modules and repository paths."""
    if any(re.search(pattern, text, re.I) for pattern in ENVIRONMENT_PATTERNS["common"]):
        return True
    module = re.search(ENVIRONMENT_PATTERNS["python"][0], text, re.I)
    if module:
        target = module.group(1).split(".")[0]
        known = {PurePosixPath(path).parts[0] for path in files} | {
            PurePosixPath(path).stem for path in files
        }
        if target not in known:
            return True
    java = re.search(ENVIRONMENT_PATTERNS["java"][0], text, re.I)
    if java and java.group(1).split(".")[-1] not in names:
        return True
    go = re.search(ENVIRONMENT_PATTERNS["go"][0], text, re.I)
    if go and not any(go.group(1).rstrip("/") in path for path in files):
        if root is not None:
            try:
                mod = (root / "go.mod").read_text(encoding="utf-8")
            except OSError:
                mod = ""
            declared = re.search(r"^\s*module\s+(\S+)", mod, re.M)
            if declared and (
                go.group(1) == declared.group(1) or go.group(1).startswith(declared.group(1) + "/")
            ):
                return False
        return True
    if re.search(ENVIRONMENT_PATTERNS["native"][0], text, re.I):
        return True
    missing = re.search(ENVIRONMENT_PATTERNS["filesystem"][0], text, re.I)
    if missing:
        value = missing.group(1)
        pure = PurePosixPath(value.replace("\\", "/"))
        if not pure.is_absolute() and not PureWindowsPath(value).is_absolute():
            return str(pure) not in files and (str(pure).startswith("../") or root is None)
        if root is None:
            return True
        try:
            return not Path(value).resolve().is_relative_to(root.resolve())
        except OSError:
            return True
    return False


def _distances(test_id: str, edges: list[Any]) -> dict[str, int]:
    outgoing: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        if edge.kind in {"calls", "http"}:
            outgoing[edge.src].add(edge.dst)
    distances = {test_id: 0}
    pending = deque([test_id])
    while pending:
        current = pending.popleft()
        if distances[current] >= 6:
            continue
        for target in sorted(outgoing[current]):
            if target not in distances:
                distances[target] = distances[current] + 1
                pending.append(target)
    return distances


def _no_change(events: list[Any], first: int, last: int) -> bool:
    return not any(event.type == "node.changed" and first < event.seq <= last for event in events)


def _flaky(history: list[dict[str, Any]], events: list[Any]) -> bool:
    recent = [row for row in history if row["status"] in {"passed", "failed", "error"}][-10:]
    if len(recent) >= 2 and recent[-1]["rerun"] and recent[-1]["status"] == "passed":
        previous = recent[-2]
        if previous["status"] in {"failed", "error"} and _no_change(
            events, previous["seq"], recent[-1]["seq"]
        ):
            return True
    flips = 0
    for old, new in zip(recent, recent[1:], strict=False):
        if not _no_change(events, old["seq"], new["seq"]):
            flips = 0
            continue
        old_failed = old["status"] in {"failed", "error"}
        new_failed = new["status"] in {"failed", "error"}
        if old_failed != new_failed:
            flips += 1
            if flips >= 2:
                return True
    return False


def _current_history(rows: list[dict[str, Any]], active_run: str | None) -> list[dict[str, Any]]:
    """Keep observations through the current status, grouping cases from one run."""
    if active_run is not None:
        matches = [
            index
            for index, row in enumerate(rows)
            if not row["rerun"] and row["run_id"] == active_run
        ]
        if not matches:
            return []
        end = matches[-1] + 1
        while end < len(rows) and rows[end]["rerun"] and rows[end]["run_id"] == active_run:
            end += 1
        rows = rows[:end]
    grouped: dict[tuple[str, bool], dict[str, Any]] = {}
    priority = {"skipped": 0, "passed": 1, "failed": 2, "error": 2}
    for row in rows:
        key = (str(row["run_id"]), bool(row["rerun"]))
        previous = grouped.get(key)
        if previous is None:
            grouped[key] = dict(row)
        else:
            if priority.get(str(row["status"]), 0) > priority.get(str(previous["status"]), 0):
                previous["status"] = row["status"]
            previous["seq"] = max(previous["seq"], row["seq"])
    return list(grouped.values())


def triage_failures(state: Path, root: Path | None = None) -> list[dict[str, Any]]:
    """Classify current failures and attach ranked, bounded culprit changes."""
    failures = current_test_state(state).failures
    if not failures:
        return []
    with Store(db_path(state)) as store:
        events = store.events_since(0)
        history = store.test_history()
        active_runs = store.test_run_ids()
        nodes = store.nodes()
        edges = store.edges()
        coverage = store.coverage_by_node()
    files = {node.path for node in nodes if node.kind == "file"}
    names = {node.name for node in nodes}
    by_test: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in history:
        by_test[row["test_id"]].append(row)
    result: list[dict[str, Any]] = []
    for original in failures:
        failure = dict(original)
        test_id = str(failure["test_id"])
        rows = _current_history(by_test.get(test_id, []), active_runs.get(test_id))
        regular = [row for row in rows if not row["rerun"] and row["status"] != "skipped"]
        text = str(failure.get("message") or "") + "\n" + str(failure.pop("text", "") or "")
        culprit: list[dict[str, Any]] = []
        introduced: str | None = None
        passing = [index for index, row in enumerate(regular) if row["status"] == "passed"]
        if environment_failure(text, files, names, root):
            kind = "environment"
        elif _flaky(rows, events):
            kind = "flaky"
        elif passing:
            kind = "regression"
            last_pass = passing[-1]
            failing = next(
                (row for row in regular[last_pass + 1 :] if row["status"] in {"failed", "error"}),
                None,
            )
            if failing is not None:
                introduced = str(failing["run_id"])
                path = set(failure.get("failure_path") or [])
                distances = _distances(to_graph_test_id(test_id), edges)
                for event in events:
                    if (
                        event.type != "node.changed"
                        or not regular[last_pass]["seq"] < event.seq <= failing["seq"]
                    ):
                        continue
                    for change in event.payload.get("changes", []):
                        node_id = change.get("id")
                        on_path = node_id in path
                        covered = test_id in coverage.get(node_id, set())
                        distance = distances.get(node_id)
                        if not (on_path or covered or distance is not None):
                            continue
                        try:
                            diff = change_diff(state, event.seq, node_id)
                        except ValueError:
                            diff = "Diff unavailable."
                        culprit.append(
                            {
                                **change,
                                "seq": event.seq,
                                "ts": event.ts,
                                "on_path": on_path,
                                "covered": covered,
                                "distance": distance,
                                "diff": diff,
                            }
                        )
                culprit.sort(
                    key=lambda item: (
                        not item["on_path"],
                        not item["covered"],
                        item["distance"] if item["distance"] is not None else 99,
                        -item["seq"],
                        item["id"],
                    )
                )
        elif len(regular) > 1:
            kind = "pre_existing"
        else:
            kind = "new_test"
        frames = failure.get("frames") or []
        suspect = (
            bool(frames)
            and all(
                isinstance(frame, dict) and _test_path(str(frame.get("path", "")))
                for frame in frames
            )
            and any(change.get("path") == test_id.partition("::")[0] for change in culprit)
        )
        failure.update(
            {
                "triage": kind,
                "introduced_in": introduced,
                "culprit_changes": culprit,
                "test_suspect": suspect,
                "flip_history": [
                    {
                        "run_id": row["run_id"],
                        "status": row["status"],
                        "seq": row["seq"],
                        "rerun": bool(row["rerun"]),
                    }
                    for row in rows[-10:]
                ],
            }
        )
        result.append(failure)
    finished = next(
        (event for event in reversed(events) if event.type == "test.run.finished"), None
    )
    stopped_by_user = finished is not None and (
        finished.payload.get("stopped") == "time_limit" or finished.payload.get("cancelled") is True
    )
    if finished is not None and not stopped_by_user:
        error = str(finished.payload.get("error") or "")
        if error and environment_failure(error, files, names, root):
            result.append(
                {
                    "test_id": "[test run]",
                    "run_id": finished.payload.get("run_id"),
                    "status": "error",
                    "message": error,
                    "frames": [],
                    "failure_path": [],
                    "triage": "environment",
                    "introduced_in": None,
                    "culprit_changes": [],
                    "test_suspect": False,
                    "flip_history": [],
                }
            )
    return result
