"""Build a bounded, inspectable diagnosis context from the local graph."""

from __future__ import annotations

import contextlib
import json
from collections import Counter
from pathlib import Path

from encomm_synapse.analysis import current_test_state, suspects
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


def build_context(root: Path, state: Path, limit: int) -> str:
    """Return the highest-priority context sections that fit the requested character limit."""
    root = root.resolve()
    failures = current_test_state(state).failures[:10]
    ranked = suspects(state, limit=5)
    with Store(db_path(state)) as store:
        nodes = store.nodes()
        events = [event for event in store.events_since(0) if event.type == "node.changed"][-20:]
    by_id = {node.id: node for node in nodes}
    mix = Counter(node.lang for node in nodes if node.kind == "file")
    adapters = [adapter.name for adapter in detect_adapters(root, load_config(state))]
    node_ids: set[str] = {item.node_id for item in ranked}
    path_rows: list[str] = []
    path_files: set[str] = set()
    for failure in failures:
        row: list[str] = []
        for node_id in failure.get("failure_path", []):
            if not isinstance(node_id, str):
                continue
            node_ids.add(node_id)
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
        path = (root / node.path).resolve()
        if not path.is_relative_to(root):
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        first = max(node.start_line, 1)
        last = min(node.end_line, first + 149, len(lines))
        excerpt = "\n".join(f"{number}: {lines[number - 1]}" for number in range(first, last + 1))
        source_rows.append(f"### {node_id}\n{excerpt}")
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
    sections = [
        "# Languages and test adapters\n" + json.dumps({"languages": mix, "adapters": adapters}),
        "# Current failures\n" + "\n".join(failure_rows),
        "# Failure paths\n" + "\n".join(path_rows),
        "# Suspects\n"
        + "\n".join(
            f"{item.node_id}: score={item.score} proximity={item.proximity}" for item in ranked
        ),
        "# Source\n" + "\n".join(source_rows),
        project_instructions(root),
        "# Recent node changes\n"
        + "\n".join(
            f"{event.ts}: {json.dumps(event.payload, ensure_ascii=False)}" for event in events
        ),
        "# Failure-path directories\n" + "\n".join(directory_rows),
    ]
    while len(sections) > 1 and len("\n\n".join(sections)) > limit:
        sections.pop(0)
    return "\n\n".join(sections)[:limit]
