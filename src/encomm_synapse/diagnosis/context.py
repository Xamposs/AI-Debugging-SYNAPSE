"""Build a bounded, inspectable diagnosis context from the local graph."""

from __future__ import annotations

import contextlib
import json
from collections import Counter
from pathlib import Path

from encomm_synapse.analysis import current_test_state, suspects
from encomm_synapse.model import Node
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import detect_adapters, load_config
from encomm_synapse.store import Store


def project_instructions(root: Path) -> str:
    """Read bounded project instructions without leaving the target tree."""
    root = root.resolve()
    instruction_rows: list[str] = []
    for relative in (
        "AGENTS.md",
        "CLAUDE.md",
        "CONTRIBUTING.md",
        ".github/copilot-instructions.md",
    ):
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace")[:4000]
        except OSError:
            continue
        instruction_rows.append(f"### {relative}\n{content}")
    return "# Project instructions\n" + "\n\n".join(instruction_rows)


def node_source(root: Path, node: Node) -> str | None:
    """Read a bounded indexed node excerpt without leaving the observed repository."""
    root = root.resolve()
    path = (root / node.path).resolve()
    if not path.is_relative_to(root):
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    first = max(node.start_line, 1)
    last = min(node.end_line, first + 149, len(lines))
    excerpt = "\n".join(f"{number}: {lines[number - 1]}" for number in range(first, last + 1))
    return f"### {node.id}\n{excerpt}"


def build_context(root: Path, state: Path, limit: int, problem_id: str | None = None) -> str:
    """Return the highest-priority context sections that fit the requested character limit."""
    root = root.resolve()
    from encomm_synapse.problems import problems

    grouped = problems(state, root)
    if problem_id is not None:
        grouped = [problem for problem in grouped if problem["id"] == problem_id]
        if not grouped:
            raise ValueError("unknown problem")
        failures = [failure for problem in grouped for failure in problem["tests"]][:10]
    else:
        failures = current_test_state(state).failures[:10]
    candidates = suspects(state, limit=15)
    ranked = candidates[:5]
    with Store(db_path(state)) as store:
        nodes = store.nodes()
        edges = store.edges()
        events = [event for event in store.events_since(0) if event.type == "node.changed"][-20:]
    by_id = {node.id: node for node in nodes}
    mix = Counter(node.lang for node in nodes if node.kind == "file")
    adapters = [adapter.name for adapter in detect_adapters(root, load_config(state))]
    node_ids: set[str] = {item.node_id for item in ranked}
    for problem in grouped:
        runtime = problem.get("runtime") or {}
        node_ids.update(item for item in runtime.get("nodes", []) if isinstance(item, str))
    path_rows: list[str] = []
    path_files: set[str] = set()
    path_nodes: set[str] = set()
    for problem in grouped:
        runtime = problem.get("runtime") or {}
        path_nodes.update(item for item in runtime.get("nodes", []) if isinstance(item, str))
    for failure in failures:
        row: list[str] = []
        for node_id in failure.get("failure_path", []):
            if not isinstance(node_id, str):
                continue
            node_ids.add(node_id)
            path_nodes.add(node_id)
            node = by_id.get(node_id)
            if node is not None:
                path_files.add(node.path)
                row.append(f"{node_id} ({node.path}:{node.start_line})")
            else:
                row.append(node_id)
        path_rows.append(f"{failure.get('test_id')}: " + " -> ".join(row))
    source_rows: list[str] = []
    for node_id in sorted(node_ids):
        node = by_id.get(node_id)
        if node is None:
            continue
        source = node_source(root, node)
        if source is not None:
            source_rows.append(source)
    reachable = set(path_nodes)
    frontier = set(path_nodes)
    for _ in range(2):
        following = {
            edge.dst for edge in edges if edge.kind in {"calls", "http"} and edge.src in frontier
        }
        frontier = following - reachable
        reachable.update(frontier)
    other_ids = reachable | {candidate.node_id for candidate in candidates}
    other_rows = [
        f"{node_id}, {by_id[node_id].path}:{by_id[node_id].start_line}"
        for node_id in sorted(other_ids)
        if node_id in by_id
    ]
    directory_rows: list[str] = []
    for relative in sorted({str(Path(path).parent) for path in path_files}):
        directory = (root / relative).resolve()
        if not directory.is_relative_to(root):
            continue
        try:
            names = sorted(item.name for item in directory.iterdir() if item.is_file())
        except OSError:
            continue
        directory_rows.append(f"{relative}: " + ", ".join(names))
    failure_rows = []
    for failure in failures:
        trace = str(failure.get("text") or "")
        run_id = failure.get("run_id")
        if not trace and isinstance(run_id, str) and run_id.isalnum():
            with contextlib.suppress(OSError):
                trace = (state / f"test-{run_id}.log").read_text(
                    encoding="utf-8", errors="replace"
                )[-4000:]
        trace = (trace or str(failure.get("frames") or ""))[:4000]
        failure_rows.append(f"{failure.get('test_id')}: {failure.get('message')}\n{trace}")
    evidence = []
    for problem in grouped:
        change = problem.get("culprit_change") or {}
        evidence.append(
            f"{problem['id']} {problem['kind']} root={problem['root_node']} "
            f"tests={', '.join(str(test['test_id']) for test in problem['tests'])}\n"
            f"Culprit {change.get('id', 'unknown')}:\n{change.get('diff', '')}"
        )
        runtime = problem.get("runtime")
        if runtime:
            evidence.append(
                f"Runtime trace:\n{runtime.get('trace', '')}\n"
                f"Log excerpt:\n{runtime.get('excerpt', '')}"
            )
    proven_rows = [
        f"{problem['id']}:\n{problem['proven_culprit']['diff']}"
        for problem in grouped
        if problem.get("proven_culprit")
    ]
    sections = [
        "# Problems, triage, and culprit diffs\n" + "\n".join(evidence),
        "# Current failures\n" + "\n".join(failure_rows),
        "# Failure paths\n" + "\n".join(path_rows),
        "# Suspects\n"
        + "\n".join(
            f"{item.node_id}: score={item.score} proximity={item.proximity}" for item in ranked
        ),
        "# Other candidates\n" + "\n".join(other_rows),
        "# Source\n" + "\n".join(source_rows),
        project_instructions(root),
        "# Languages and test adapters\n" + json.dumps({"languages": mix, "adapters": adapters}),
        "# Recent node changes\n"
        + "\n".join(
            f"{event.ts}: {json.dumps(event.payload, ensure_ascii=False)}" for event in events
        ),
        "# Failure-path directories\n" + "\n".join(directory_rows),
    ]
    if proven_rows:
        sections.insert(0, "# Proven culprit\n" + "\n".join(proven_rows))
    return "\n\n".join(sections)[:limit]
