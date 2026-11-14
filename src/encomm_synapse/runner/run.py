"""Run the target's tests, parse the JUnit report and map failures onto the graph."""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from encomm_synapse.model import Node
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import (
    Adapter,
    TestConfig,
    detect_adapter,
    load_config,
)
from encomm_synapse.runner.frames import Frame, extract_frames
from encomm_synapse.runner.junit import CaseResult, parse_junit
from encomm_synapse.store import Store

KEEP_RUNS = 5
NO_ADAPTER = "no test runner detected; set a command"
ZERO_TOTALS = {"tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}

DrivePattern = re.compile(r"^[A-Za-z]:/")


@dataclass(frozen=True)
class RunSummary:
    """Outcome of one ``TestRunner.run`` call."""

    run_id: str
    adapter: str | None
    exit_code: int | None
    duration_ms: int
    totals: dict[str, int]
    failures: list[dict[str, Any]]
    error: str | None


def _totals(cases: list[CaseResult]) -> dict[str, int]:
    return {
        "tests": len(cases),
        "passed": sum(1 for case in cases if case.status == "passed"),
        "failed": sum(1 for case in cases if case.status == "failed"),
        "errors": sum(1 for case in cases if case.status == "error"),
        "skipped": sum(1 for case in cases if case.status == "skipped"),
    }


def resolve_test_id(
    classname: str, name: str, file_paths: set[str], node_ids: set[str]
) -> tuple[str, str | None]:
    """Return ``(test_id, own_node_id)`` for one JUnit case.

    ``own_node_id`` is the graph node of the test function when it exists.
    """
    file: str | None = None
    class_parts: list[str] = []
    if "/" in classname and classname in file_paths:
        file = classname
    else:
        segments = [segment for segment in classname.split(".") if segment]
        for index in range(len(segments), 0, -1):
            candidate = "/".join(segments[:index]) + ".py"
            if candidate in file_paths:
                file = candidate
                class_parts = segments[index:]
                break
    if file is None:
        return f"{classname}::{name}", None

    base = name.split("[", 1)[0]
    qualname = ".".join([*class_parts, base])
    node_id = f"{file}::{qualname}"
    if node_id in node_ids:
        return node_id, node_id
    return f"{file}::{name}", None


def _normalise_frame(root: Path, raw: str) -> str | None:
    """Return ``raw`` as a POSIX path relative to ``root``, or None when it is outside."""
    text = raw.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    absolute = text.startswith("/") or DrivePattern.match(text) is not None
    if not absolute:
        if text == ".." or text.startswith("../") or "/../" in text:
            return None
        return PurePosixPath(text).as_posix()
    try:
        return Path(text).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return None


def _innermost(nodes: list[Node], line: int) -> str | None:
    best: Node | None = None
    for node in nodes:
        if node.kind == "file":
            continue
        if not node.start_line <= line <= node.end_line:
            continue
        if best is None or (node.start_line, -node.end_line) > (best.start_line, -best.end_line):
            best = node
    return best.id if best is not None else None


def failure_path(
    root: Path,
    text: str,
    own_node: str | None,
    nodes_by_path: dict[str, list[Node]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return the normalised frames and the chain of nodes from test to failing point."""
    frames: list[Frame] = extract_frames(text)
    out_frames: list[dict[str, Any]] = []
    path: list[str] = []
    for frame in frames:
        relative = _normalise_frame(root, frame.path)
        if relative is None:
            continue
        out_frames.append({"path": relative, "line": frame.line})
        node_id = _innermost(nodes_by_path.get(relative, []), frame.line)
        if node_id is None:
            continue
        if not path or path[-1] != node_id:
            path.append(node_id)
    if own_node is not None and (not path or path[0] != own_node):
        if path and path[-1] == own_node:
            path.reverse()
        else:
            path.insert(0, own_node)
    return out_frames, path


def _prune(state_dir: Path) -> None:
    """Keep only the newest ``KEEP_RUNS`` JUnit reports and logs."""
    newest: dict[str, float] = {}
    for pattern in ("junit-*.xml", "test-*.log"):
        for candidate in state_dir.glob(pattern):
            run_id = candidate.stem.split("-", 1)[-1]
            try:
                stamp = candidate.stat().st_mtime
            except OSError:
                continue
            newest[run_id] = max(newest.get(run_id, 0.0), stamp)
    for run_id in sorted(newest, key=lambda item: newest[item], reverse=True)[KEEP_RUNS:]:
        for pattern in (f"junit-{run_id}.xml", f"test-{run_id}.log"):
            target = state_dir / pattern
            try:
                target.unlink()
            except OSError:
                continue


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    """Stop the runner and everything it started; test suites spawn helper processes."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    else:
        killpg = getattr(os, "killpg", None)
        if killpg is not None:
            with contextlib.suppress(ProcessLookupError):
                killpg(process.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    with contextlib.suppress(OSError):
        process.kill()


class TestRunner:
    """Runs the tests of ``root`` and writes JUnit, logs and events to ``state_dir``."""

    __test__ = False

    def __init__(self, root: Path, state_dir: Path) -> None:
        self.root = root.resolve()
        self.state_dir = state_dir

    def config(self) -> TestConfig:
        """Return the per-project test configuration."""
        return load_config(self.state_dir)

    def adapter(self) -> Adapter | None:
        """Return the configured or detected adapter for this target."""
        return detect_adapter(self.root, self.config())

    def run(self, trigger: str = "manual", run_id: str | None = None) -> RunSummary:
        """Run the tests once and append the corresponding events."""
        identifier = run_id or uuid.uuid4().hex[:16]
        started = time.perf_counter()
        config = load_config(self.state_dir)
        adapter = detect_adapter(self.root, config)
        if adapter is None:
            return RunSummary(
                run_id=identifier,
                adapter=None,
                exit_code=None,
                duration_ms=0,
                totals=dict(ZERO_TOTALS),
                failures=[],
                error=NO_ADAPTER,
            )

        self.state_dir.mkdir(parents=True, exist_ok=True)
        junit = self.state_dir / f"junit-{identifier}.xml"
        log = self.state_dir / f"test-{identifier}.log"
        for stale in (junit, log):
            try:
                stale.unlink()
            except OSError:
                continue

        command, extra_env = adapter.resolve(junit)
        env = dict(os.environ)
        env.update(extra_env)
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        self._append(
            "test.run.started",
            {
                "run_id": identifier,
                "trigger": trigger,
                "adapter": adapter.name,
                "command": command,
            },
        )

        error: str | None = None
        exit_code: int | None = None
        timed_out = False
        try:
            with log.open("wb") as handle:
                process = subprocess.Popen(
                    command,
                    cwd=self.root,
                    env=env,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                )
                try:
                    exit_code = process.wait(timeout=config.timeout_s)
                except subprocess.TimeoutExpired:
                    _kill_tree(process)
                    process.wait()
                    timed_out = True
                    error = f"test run timed out after {config.timeout_s:g}s"
                    with log.open("ab") as tail:
                        tail.write(b"\n[timeout]\n")
        except OSError as exc:
            error = f"could not start the test command: {exc}"

        duration_ms = int((time.perf_counter() - started) * 1000)
        cases = parse_junit(junit) if junit.is_file() and not timed_out else []
        totals = _totals(cases)
        if error is None and not junit.is_file():
            error = "the test run produced no JUnit report"

        failures: list[dict[str, Any]] = []
        if cases:
            with Store(db_path(self.state_dir)) as store:
                nodes = store.nodes()
            file_paths = {node.path for node in nodes if node.kind == "file"}
            node_ids = {node.id for node in nodes}
            nodes_by_path: dict[str, list[Node]] = {}
            for node in nodes:
                nodes_by_path.setdefault(node.path, []).append(node)

            for case in cases:
                if case.status not in ("failed", "error"):
                    continue
                test_id, own_node = resolve_test_id(case.classname, case.name, file_paths, node_ids)
                frames, path = failure_path(self.root, case.text, own_node, nodes_by_path)
                payload: dict[str, Any] = {
                    "run_id": identifier,
                    "test_id": test_id,
                    "classname": case.classname,
                    "name": case.name,
                    "status": case.status,
                    "message": case.message,
                    "frames": frames,
                    "failure_path": path,
                }
                failures.append(payload)
                self._append("test.result", payload)

        summary = RunSummary(
            run_id=identifier,
            adapter=adapter.name,
            exit_code=exit_code,
            duration_ms=duration_ms,
            totals=totals,
            failures=failures,
            error=error,
        )
        self._append(
            "test.run.finished",
            {
                "run_id": identifier,
                "trigger": trigger,
                "adapter": adapter.name,
                "exit_code": exit_code,
                "duration_ms": duration_ms,
                "totals": totals,
                "error": error,
            },
        )
        _prune(self.state_dir)
        return summary

    def _append(self, event_type: str, payload: dict[str, Any]) -> None:
        with Store(db_path(self.state_dir)) as store:
            store.append_event(event_type, payload)
