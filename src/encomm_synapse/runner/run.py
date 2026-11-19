"""Run the target's tests, parse the JUnit report and map failures onto the graph."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from encomm_synapse import jobs, proc
from encomm_synapse.analysis import suspects, to_graph_test_id, to_pytest_node_id
from encomm_synapse.model import Node
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import (
    Adapter,
    TestConfig,
    detect_adapter,
    detect_adapters,
    format_limit,
    load_config,
    run_limit,
)
from encomm_synapse.runner.frames import Frame, extract_frames
from encomm_synapse.runner.junit import CaseResult, parse_junit
from encomm_synapse.runner.progress import RunProgress
from encomm_synapse.store import Store

KEEP_RUNS = 5
NO_ADAPTER = "no test runner detected; set a command"
ZERO_TOTALS = {"tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
PLUGIN_NAME = "synapse_trace.py"
SELECTION_LIMIT = 20_000
TRACING_VERSION = (3, 12)
LOCK_NAME = "tests.lock"
LOCK_STALE_MARGIN_S = 60.0
LOCK_HEARTBEAT_S = 30.0
RUN_BUSY = "a test run is already active for this project"

DrivePattern = re.compile(r"^[A-Za-z]:/")
_TRACING_SUPPORT: dict[str, bool] = {}


class RunBusyError(RuntimeError):
    """Another process is already running the tests of this project."""


def lock_path(state_dir: Path) -> Path:
    """Return the cross-process run lock file of ``state_dir``."""
    return state_dir / LOCK_NAME


def _lock_is_fresh(path: Path, timeout_s: float) -> bool:
    """Return True when ``path`` exists and is younger than the stale limit."""
    try:
        age_s = time.time() - path.stat().st_mtime
    except OSError:
        return False
    return age_s < timeout_s + LOCK_STALE_MARGIN_S


def run_lock_held(state_dir: Path, timeout_s: float) -> bool:
    """Return True when a fresh run lock says another run is active for this project."""
    return _lock_is_fresh(lock_path(state_dir), timeout_s)


class RunLock:
    """Serialises test runs across processes through ``state_dir / tests.lock``.

    The lock is created exclusively, carries the ``pid``, ``run_id`` and start time of
    its owner, and is replaced when it is older than ``timeout_s + 60`` seconds. The
    ``pid`` is recorded for humans only: probing it would kill the other process on
    Windows.
    """

    def __init__(self, state_dir: Path, run_id: str, timeout_s: float) -> None:
        self.path = lock_path(state_dir)
        self.run_id = run_id
        self.timeout_s = timeout_s

    @contextlib.contextmanager
    def _serialize(self) -> Iterator[None]:
        """Serialize lock-file changes with a crash-released SQLite write transaction."""
        connection = sqlite3.connect(self.path.with_name("tests-lock.db"), timeout=30)
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield
            connection.commit()
        finally:
            connection.close()

    def acquire(self) -> None:
        """Create the lock file, replace a stale one, or raise ``RunBusyError``."""
        payload = json.dumps(
            {
                "pid": os.getpid(),
                "run_id": self.run_id,
                "started_at": datetime.now(UTC).isoformat(),
            }
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._serialize():
            try:
                handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if _lock_is_fresh(self.path, self.timeout_s):
                    raise RunBusyError(RUN_BUSY) from None
                with contextlib.suppress(FileNotFoundError):
                    self.path.unlink()
                try:
                    handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    raise RunBusyError(RUN_BUSY) from None
            try:
                with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(payload)
                    stream.flush()
            except BaseException:
                with contextlib.suppress(OSError):
                    self.path.unlink()
                raise

    def touch(self) -> None:
        """Refresh the lock's age so a long run without a time limit is never seen as stale."""
        with contextlib.suppress(OSError):
            os.utime(self.path, None)

    def release(self) -> None:
        """Remove our lock, but not a newer lock that replaced an expired one."""
        with self._serialize():
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
                if payload.get("pid") == os.getpid() and payload.get("run_id") == self.run_id:
                    self.path.unlink()
            except (OSError, ValueError, AttributeError):
                pass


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
    traced: bool = False
    selection: list[str] | None = None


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
    normal = classname.replace("\\", "/").removeprefix("./")
    if normal in file_paths:
        file = normal
    else:
        extensions = (
            ".py",
            ".java",
            ".kt",
            ".go",
            ".rs",
            ".js",
            ".jsx",
            ".ts",
            ".tsx",
            ".rb",
            ".c",
            ".cc",
            ".cpp",
            ".cs",
        )
        segments = [segment for segment in classname.split(".") if segment]
        for index in range(len(segments), 0, -1):
            prefix = "/".join(segments[:index])
            candidates = {
                path
                for path in file_paths
                for ext in extensions
                if path == prefix + ext or path.endswith("/" + prefix + ext)
            }
            if len(candidates) == 1:
                file = next(iter(candidates))
                class_parts = segments[index:]
                if file.endswith((".java", ".kt", ".cs")):
                    class_parts.insert(0, segments[index - 1])
                break
        if file is None and normal:
            package = normal.strip("/")
            go_candidates = {
                path
                for path in file_paths
                if path.endswith("_test.go")
                and (
                    PurePosixPath(path).parent.as_posix() == "."
                    or package.endswith("/" + PurePosixPath(path).parent.as_posix())
                    or package == PurePosixPath(path).parent.as_posix()
                )
                and f"{path}::{name.split('/')[0]}" in node_ids
            }
            if len(go_candidates) == 1:
                file = next(iter(go_candidates))
        if file is None:
            suffix = classname.replace("::", ".").split(".")[-1]
            base = name.split("[", 1)[0].split("/", 1)[0]
            candidates = {
                node_id
                for node_id in node_ids
                if node_id.partition("::")[2] in {base, f"{suffix}.{base}"}
                and (
                    "/test/" in "/" + node_id.lower()
                    or "/tests/" in "/" + node_id.lower()
                    or ".test." in node_id
                    or ".spec." in node_id
                    or "_test." in node_id
                    or "_spec." in node_id
                    or "test_" in node_id.lower()
                    or "tests." in node_id.lower()
                )
            }
            if len(candidates) == 1:
                found = next(iter(candidates))
                return found, found
    if file is None:
        return f"{classname}::{name}", None

    base = name.split("[", 1)[0].split("/", 1)[0]
    qualname = ".".join([*class_parts, base])
    node_id = f"{file}::{qualname}"
    if node_id in node_ids:
        return node_id, node_id
    simple_id = f"{file}::{base}"
    if simple_id in node_ids:
        return simple_id, simple_id
    method = base.rsplit(".", 1)[-1]
    for possible in (
        ".".join([*class_parts, method]),
        f"{PurePosixPath(file).stem}.{method}",
        method,
    ):
        candidate = f"{file}::{possible}"
        if candidate in node_ids:
            return candidate, candidate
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
        if relative not in nodes_by_path:
            matches = [path for path in nodes_by_path if path.endswith("/" + relative)]
            if len(matches) != 1:
                continue
            relative = matches[0]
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


def _supports_tracing(python: str, state: Path) -> bool:
    """Return True when ``python`` is 3.12 or newer; the answer is cached per interpreter."""
    cached = _TRACING_SUPPORT.get(python)
    if cached is not None:
        return cached
    supported = False
    try:
        probe = jobs.run(
            [python, "-c", "import sys; print(sys.version_info[0], sys.version_info[1])"],
            state,
            timeout=60,
        )
        major, minor = (int(part) for part in probe.stdout.split()[:2])
        supported = (major, minor) >= TRACING_VERSION
    except (OSError, ValueError, subprocess.SubprocessError):
        supported = False
    _TRACING_SUPPORT[python] = supported
    return supported


def _install_plugin(state_dir: Path) -> Path:
    """Copy the tracing plugin into the state directory and return its folder."""
    plugin_dir = state_dir / "plugin"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    installed = plugin_dir / PLUGIN_NAME
    source = Path(__file__).parent / PLUGIN_NAME
    data = source.read_bytes()
    if not installed.is_file() or installed.read_bytes() != data:
        installed.write_bytes(data)
    return plugin_dir


def _install_progress_plugin(state_dir: Path) -> Path:
    plugin_dir = state_dir / "plugin"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).parent / "progress_plugin.py"
    destination = plugin_dir / "synapse_progress.py"
    data = source.read_bytes()
    if not destination.is_file() or destination.read_bytes() != data:
        destination.write_bytes(data)
    return plugin_dir


def _decorator_node(nodes: list[Node], first_line: int) -> str | None:
    """Return the node whose start line is the smallest one within ten lines after a hit."""
    best: Node | None = None
    for node in nodes:
        if node.kind == "file":
            continue
        if not first_line <= node.start_line <= first_line + 10:
            continue
        if best is None or node.start_line < best.start_line:
            best = node
    return best.id if best is not None else None


def _hit_node(nodes: list[Node], line: int) -> str | None:
    """Map one trace hit to the innermost node, falling back to the decorator rule."""
    innermost = _innermost(nodes, line)
    if innermost is not None:
        return innermost
    return _decorator_node(nodes, line)


def _ingest(
    root: Path,
    state_dir: Path,
    trace: Path,
    cases: list[CaseResult],
    run_id: str,
    details: dict[str, str],
) -> None:
    """Write coverage rows and the statuses (with their failure detail) of ``cases``."""
    with Store(db_path(state_dir)) as store:
        nodes = store.nodes()
        file_paths = {node.path for node in nodes if node.kind == "file"}
        node_ids = {node.id for node in nodes}
        nodes_by_path: dict[str, list[Node]] = {}
        for node in nodes:
            nodes_by_path.setdefault(node.path, []).append(node)

        coverage: dict[str, list[str]] = {}
        if trace.is_file():
            try:
                raw = json.loads(trace.read_text("utf-8"))
            except (OSError, ValueError):
                raw = {}
            if isinstance(raw, dict):
                for nodeid, hits in raw.items():
                    if not isinstance(nodeid, str) or not isinstance(hits, list):
                        continue
                    test_id = to_graph_test_id(nodeid)
                    covered: set[str] = set()
                    for hit in hits:
                        if not isinstance(hit, (list, tuple)) or len(hit) != 2:
                            continue
                        filename, first_line = hit
                        if not isinstance(filename, str) or not isinstance(first_line, int):
                            continue
                        relative = _normalise_frame(root, filename)
                        if relative is None:
                            continue
                        mapped = _hit_node(nodes_by_path.get(relative, []), first_line)
                        if mapped is None or mapped == test_id:
                            continue
                        covered.add(mapped)
                    coverage[test_id] = sorted(covered)
        if coverage:
            store.replace_coverage(coverage)

        finished_at = datetime.now(UTC).isoformat()
        statuses: dict[str, tuple[str, str, str, str, str | None]] = {}
        priority = {"skipped": 0, "passed": 1, "failed": 2, "error": 2}
        existing_statuses = store.test_statuses()
        existing_runs = store.test_run_ids()
        existing_details = store.test_details()
        for case in cases:
            test_id, _own_node = resolve_test_id(case.classname, case.name, file_paths, node_ids)
            previous = statuses.get(test_id)
            if previous is None and existing_runs.get(test_id) == run_id:
                old_status = existing_statuses[test_id]
                previous = (test_id, old_status, run_id, finished_at, existing_details.get(test_id))
                statuses[test_id] = previous
            if previous is None or priority[case.status] > priority[previous[1]]:
                statuses[test_id] = (
                    test_id,
                    case.status,
                    run_id,
                    finished_at,
                    json.dumps(
                        {**json.loads(details.get(test_id, "{}")), "duration_s": case.time_s}
                    ),
                )
        if statuses:
            store.set_test_statuses(statuses.values())


def _prune(state_dir: Path) -> None:
    """Keep only the newest ``KEEP_RUNS`` JUnit reports, logs and traces."""
    newest: dict[str, float] = {}
    artifacts: dict[str, list[Path]] = {}
    for pattern in ("junit-*.xml", "test-*.log", "trace-*.json"):
        for candidate in state_dir.glob(pattern):
            parts = candidate.stem.split("-", 2)
            run_id = parts[1] if len(parts) > 1 else candidate.stem
            try:
                stamp = candidate.stat().st_mtime
            except OSError:
                continue
            newest[run_id] = max(newest.get(run_id, 0.0), stamp)
            artifacts.setdefault(run_id, []).append(candidate)
    for run_id in sorted(newest, key=lambda item: newest[item], reverse=True)[KEEP_RUNS:]:
        for target in artifacts[run_id]:
            try:
                target.unlink()
            except OSError:
                continue


def _kill_tree(process: subprocess.Popen[Any]) -> None:
    """Stop the runner and everything it started; test suites spawn helper processes."""
    if sys.platform == "win32":
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
                timeout=3,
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

    def __init__(
        self,
        root: Path,
        state_dir: Path,
        extra_pythonpath: Sequence[Path] = (),
        adapter_names: Sequence[str] | None = None,
        excluded_env_values: Sequence[str] = (),
    ) -> None:
        self.root = root.resolve()
        self.state_dir = state_dir
        self.extra_pythonpath = tuple(extra_pythonpath)
        self.adapter_names = frozenset(adapter_names) if adapter_names is not None else None
        self.excluded_env_values = tuple(value for value in excluded_env_values if value)
        self._cancelled = threading.Event()
        self._process_lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._progress: RunProgress | None = None

    def progress(self) -> dict[str, Any] | None:
        if self._progress is None:
            return None
        return {**self._progress.snapshot(), "cancelling": self._cancelled.is_set()}

    def cancel(self) -> None:
        """Request cancellation and terminate the current test process tree."""
        self._cancelled.set()
        with self._process_lock:
            process = self._process
        if process is not None and process.poll() is None:
            _kill_tree(process)

    def track_process(self, process: subprocess.Popen[bytes]) -> None:
        jobs.register(process, self.state_dir)
        with self._process_lock:
            self._process = process
            cancelled = self._cancelled.is_set()
        if cancelled and process.poll() is None:
            _kill_tree(process)

    def clear_process(self, process: subprocess.Popen[bytes]) -> None:
        jobs.unregister(process)
        with self._process_lock:
            if self._process is process:
                self._process = None

    def process_environment(self) -> dict[str, str]:
        """Copy the environment without configured secrets for isolated verification."""
        return {
            key: value
            for key, value in os.environ.items()
            if not any(secret in value for secret in self.excluded_env_values)
        }

    def config(self) -> TestConfig:
        """Return the per-project test configuration."""
        return load_config(self.state_dir)

    def adapter(self) -> Adapter | None:
        """Return the configured or detected adapter for this target."""
        return detect_adapter(self.root, self.config())

    def run(
        self,
        trigger: str = "manual",
        run_id: str | None = None,
        selection: list[str] | None = None,
    ) -> RunSummary:
        """Run the tests once and append the corresponding events.

        Raises ``RunBusyError`` (without starting a process) when another process holds
        the run lock of this project.
        """
        identifier = run_id or uuid.uuid4().hex[:16]
        state = self.state_dir.resolve()
        if state == self.root or state.is_relative_to(self.root):
            raise ValueError("test state directory must be outside the target")
        config = load_config(self.state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock = RunLock(self.state_dir, identifier, config.timeout_s)
        lock.acquire()
        beating = threading.Event()

        def heartbeat() -> None:
            while not beating.wait(LOCK_HEARTBEAT_S):
                lock.touch()

        threading.Thread(target=heartbeat, name="synapse-run-lock", daemon=True).start()
        try:
            with Store(db_path(self.state_dir)) as store:
                previous = store.test_statuses()
                start_seq = store.latest_seq()
                files = {record.path: record.sha256 for record in store.files()}
            adapters = detect_adapters(self.root, config)
            if self.adapter_names is not None:
                adapters = [adapter for adapter in adapters if adapter.name in self.adapter_names]
            if not adapters:
                return RunSummary(
                    run_id=identifier,
                    adapter=None,
                    exit_code=None,
                    duration_ms=0,
                    totals=dict(ZERO_TOTALS),
                    failures=[],
                    error=NO_ADAPTER,
                )
            adapter = adapters[0]
            if selection and adapter.name == "custom" and len(adapters) == 1 and trigger == "auto":
                from encomm_synapse.analysis import current_test_state

                known = current_test_state(self.state_dir).known_tests
                if known > 300:
                    self._append(
                        "test.selection.skipped",
                        {
                            "adapter": "custom",
                            "count": known,
                            "reason": "too many tests; run manually",
                        },
                    )
                    return RunSummary(identifier, "custom", None, 0, dict(ZERO_TOTALS), [], None)
                selection = None
            if selection and adapter.name == "custom" and len(adapters) == 1:
                return RunSummary(
                    run_id=identifier,
                    adapter=adapter.name,
                    exit_code=None,
                    duration_ms=0,
                    totals=dict(ZERO_TOTALS),
                    failures=[],
                    error="selective test runs are only supported for pytest",
                    selection=list(selection),
                )
            if len(adapters) == 1 and adapter.name in {"pytest", "custom"}:
                summary = self._run(identifier, trigger, selection, config, adapter)
            else:
                from encomm_synapse.runner.multirun import run_adapters

                summary = run_adapters(self, identifier, trigger, selection, config, adapters)
            if config.rerun_failed and trigger != "flaky-rerun" and not self._cancelled.is_set():
                new_failures = [
                    str(failure["test_id"])
                    for failure in summary.failures
                    if previous.get(str(failure["test_id"])) not in {"failed", "error"}
                ]
                if new_failures:
                    self._rerun_failures(identifier, new_failures, start_seq, files)
            from encomm_synapse.problems import problems
            from encomm_synapse.triage import triage_failures

            grouped = problems(self.state_dir, self.root)
            self._append(
                "problems.updated",
                {
                    "run_id": identifier,
                    "problems": grouped,
                    "flaky": [
                        item
                        for item in triage_failures(self.state_dir, self.root)
                        if item["triage"] == "flaky"
                    ],
                },
            )
            return summary
        finally:
            beating.set()
            lock.release()

    def _unchanged_since(self, seq: int, files: dict[str, str]) -> bool:
        """Avoid attributing a rerun flip to flakiness if a watched source changed."""
        with Store(db_path(self.state_dir)) as store:
            events = store.events_since(seq)
        if any(
            event.type == "node.changed"
            or (event.type == "graph.indexed" and event.payload.get("changed_files"))
            for event in events
        ):
            return False
        for relative, digest in files.items():
            try:
                if hashlib.sha256((self.root / relative).read_bytes()).hexdigest() != digest:
                    return False
            except OSError:
                return False
        return True

    def _rerun_failures(
        self, run_id: str, failures: list[str], start_seq: int, files: dict[str, str]
    ) -> None:
        """Run new failures in a private state copy, keeping the public run log unchanged."""
        if not self._unchanged_since(start_seq, files):
            return
        directory = self.state_dir / "reruns"
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="rerun-", dir=directory) as temporary:
            child = Path(temporary)
            with (
                contextlib.closing(sqlite3.connect(db_path(self.state_dir))) as source,
                contextlib.closing(sqlite3.connect(db_path(child))) as destination,
            ):
                source.backup(destination)
            config = self.state_dir / "tests.json"
            if config.is_file():
                shutil.copyfile(config, child / config.name)
            runner = TestRunner(
                self.root,
                child,
                extra_pythonpath=self.extra_pythonpath,
                adapter_names=tuple(self.adapter_names) if self.adapter_names is not None else None,
                excluded_env_values=self.excluded_env_values,
            )
            selected_adapter = runner.adapter()
            selection = (
                None
                if selected_adapter is not None and selected_adapter.name == "custom"
                else failures
            )
            summary = runner.run(trigger="flaky-rerun", selection=selection)
            if summary.error or not self._unchanged_since(start_seq, files):
                return
            with Store(db_path(child)) as store:
                statuses = store.test_statuses_for_run(summary.run_id)
            with Store(db_path(self.state_dir)) as store:
                store.add_rerun_history(
                    run_id, {key: value for key, value in statuses.items() if key in failures}
                )

    def _run(
        self,
        identifier: str,
        trigger: str,
        selection: list[str] | None,
        config: TestConfig,
        adapter: Adapter,
    ) -> RunSummary:
        """Run the tests with the run lock held and append the corresponding events."""
        started = time.perf_counter()
        junit = self.state_dir / f"junit-{identifier}.xml"
        log = self.state_dir / f"test-{identifier}.log"
        trace = self.state_dir / f"trace-{identifier}.json"
        for stale in (junit, log, trace):
            try:
                stale.unlink()
            except OSError:
                continue

        traced = adapter.name == "pytest" and _supports_tracing(adapter.python, self.state_dir)
        plugin_dir: Path | None = None
        progress: RunProgress | None = None
        if adapter.name == "pytest":
            plugin_dir = _install_progress_plugin(self.state_dir)
            progress_path = self.state_dir / f"progress-{identifier}.jsonl"
            progress_path.unlink(missing_ok=True)
            progress = RunProgress(
                progress_path, identifier, lambda payload: self._append("test.progress", payload)
            )
            self._progress = progress
            if traced:
                _install_plugin(self.state_dir)

        command, extra_env = adapter.resolve(junit, self.root)
        env = self.process_environment()
        env.update(extra_env)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        temporary = self.state_dir / f"t-{identifier}"
        temporary.mkdir(parents=True, exist_ok=True)
        env.update({"TEMP": str(temporary), "TMP": str(temporary), "TMPDIR": str(temporary)})
        if plugin_dir is not None:
            command.insert(command.index("pytest") + 1, "-p")
            command.insert(command.index("pytest") + 2, "synapse_progress")
            if traced:
                command.insert(command.index("pytest") + 1, "-p")
                command.insert(command.index("pytest") + 2, "synapse_trace")
            previous_path = env.get("PYTHONPATH")
            env["PYTHONPATH"] = (
                str(plugin_dir) + os.pathsep + previous_path if previous_path else str(plugin_dir)
            )
            if traced:
                env["SYNAPSE_TRACE_OUT"] = str(trace)
            assert progress is not None
            env["SYNAPSE_PROGRESS_OUT"] = str(progress.path)
            command.append(f"--basetemp={temporary / 'p'}")

        if self.extra_pythonpath:
            entries = [str(path) for path in self.extra_pythonpath]
            if env.get("PYTHONPATH"):
                entries.append(env["PYTHONPATH"])
            env["PYTHONPATH"] = os.pathsep.join(entries)

        selected: list[str] | None = None
        if selection and adapter.name == "pytest":
            pytest_ids = [to_pytest_node_id(test_id) for test_id in selection]
            if len(" ".join(pytest_ids)) > SELECTION_LIMIT:
                pytest_ids = sorted({node_id.split("::", 1)[0] for node_id in pytest_ids})
            command.extend(pytest_ids)
            selected = list(selection)

        self._append(
            "test.run.started",
            {
                "run_id": identifier,
                "trigger": trigger,
                "adapter": adapter.name,
                "command": command,
                "selection": selected,
                "traced": traced,
            },
        )

        error: str | None = None
        exit_code: int | None = None
        timed_out = False
        limit = run_limit(config, trigger)
        if progress is not None:
            progress.start()
        try:
            with log.open("wb") as handle:
                process = proc.popen(
                    command,
                    long_job=True,
                    cwd=self.root,
                    env=env,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=os.name != "nt",
                )
                self.track_process(process)
                try:
                    exit_code = process.wait(timeout=limit)
                except subprocess.TimeoutExpired:
                    _kill_tree(process)
                    process.wait()
                    timed_out = True
                    assert limit is not None
                    error = f"stopped after {format_limit(limit)} (time limit)"
                    with log.open("ab") as tail:
                        tail.write(b"\n[stopped: time limit]\n")
                finally:
                    self.clear_process(process)
        except OSError as exc:
            error = f"could not start the test command: {exc}"

        completed = progress.finish() if progress is not None else []

        if self._cancelled.is_set():
            error = "cancelled"

        duration_ms = int((time.perf_counter() - started) * 1000)
        try:
            cases = parse_junit(junit) if junit.is_file() and not timed_out else []
        except (OSError, ET.ParseError):
            if not self._cancelled.is_set():
                raise
            cases = []
        if (self._cancelled.is_set() or timed_out) and not cases:
            cases = completed
        totals = _totals(cases)
        if error is None and not junit.is_file():
            error = "the test run produced no JUnit report"

        failures: list[dict[str, Any]] = []
        details: dict[str, str] = {}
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
                details[test_id] = json.dumps({**payload, "text": case.text})
                self._append("test.result", payload)

        if cases or trace.is_file():
            _ingest(self.root, self.state_dir, trace, cases, identifier, details)

        summary = RunSummary(
            run_id=identifier,
            adapter=adapter.name,
            exit_code=exit_code,
            duration_ms=duration_ms,
            totals=totals,
            failures=failures,
            error=error,
            traced=traced,
            selection=selected,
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
                "cancelled": self._cancelled.is_set(),
                "stopped": "time_limit" if timed_out else None,
                "limit_s": limit,
                "selection": selected,
            },
        )
        self._append(
            "suspicion.updated",
            {
                "suspects": [
                    {
                        "node_id": suspect.node_id,
                        "score": suspect.score,
                        "proximity": suspect.proximity,
                        "failed": suspect.failed,
                        "passed": suspect.passed,
                    }
                    for suspect in suspects(self.state_dir)
                ]
            },
        )
        _prune(self.state_dir)
        return summary

    def _append(self, event_type: str, payload: dict[str, Any]) -> None:
        with Store(db_path(self.state_dir)) as store:
            store.append_event(event_type, payload)
