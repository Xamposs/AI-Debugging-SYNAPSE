"""Bounded agent check over changes observed since a previous check."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from encomm_synapse import proc
from encomm_synapse.analysis import current_test_state, select_tests
from encomm_synapse.graph.indexer import SKIP_DIRS, Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.paths import db_path
from encomm_synapse.problems import problems
from encomm_synapse.runner.adapters import detect_adapters, load_config
from encomm_synapse.runner.run import RunBusyError, RunLock, TestRunner, _kill_tree, run_lock_held
from encomm_synapse.runner.selection import selection_args
from encomm_synapse.server.tests import MAX_AUTO_TESTS
from encomm_synapse.store import Store
from encomm_synapse.triage import triage_failures

SETTLE_S = 2.0
POLL_S = 0.2
DEFAULT_TIMEOUT = 120.0


def _signature(root: Path, deadline: float) -> dict[str, str]:
    """Hash observed files so a check does not trust an unwatched or unsettled edit."""
    found: dict[str, str] = {}

    def on_error(error: OSError) -> None:
        raise error

    for directory, dirs, names in os.walk(root, onerror=on_error):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(names):
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out while checking files")
            path = Path(directory) / name
            before = path.stat()
            if not stat.S_ISREG(before.st_mode):
                continue
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = path.stat()
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                raise RuntimeError("files changed while checking")
            found[path.relative_to(root).as_posix()] = digest
    return found


def _node_seq(state: Path) -> int:
    with Store(db_path(state)) as store:
        event = store.latest_event("node.changed")
    return event.seq if event else 0


def _index_for_check(root: Path, state: Path, timeout: float) -> bool:
    indexer = Indexer(root, state, lock_timeout=timeout)

    def append(changes: list[Any], seq: int | None) -> None:
        if changes and not indexer.was_cold:
            LiveIndexer(root, state)._append_changes(changes, seq)

    indexer.on_indexed = append
    _, changes = indexer.index_with_changes()
    return bool(changes) and not indexer.was_cold


def _settle(root: Path, state: Path, deadline: float) -> dict[str, str]:
    last_signature: dict[str, str] | None = None
    last_node = _node_seq(state)
    changed_at = time.monotonic()
    while time.monotonic() < deadline:
        try:
            signature = _signature(root, deadline)
        except RuntimeError:
            last_signature = None
            changed_at = time.monotonic()
            continue
        node_seq = _node_seq(state)
        if signature != last_signature or node_seq != last_node:
            changed_at = time.monotonic()
            last_signature, last_node = signature, node_seq
        timeout = load_config(state).timeout_s
        busy = run_lock_held(state, timeout)
        if busy:
            changed_at = time.monotonic()
        elif time.monotonic() - changed_at >= SETTLE_S:
            remaining = max(0.0, deadline - time.monotonic())
            if _index_for_check(root, state, remaining):
                last_node = _node_seq(state)
                changed_at = time.monotonic()
                continue
            if _signature(root, deadline) == signature:
                return signature
            last_signature = None
            changed_at = time.monotonic()
        time.sleep(min(POLL_S, max(0.0, deadline - time.monotonic())))
    raise TimeoutError("timed out waiting for the watcher or a test run")


def _remove_stopped_lock(state: Path, run_id: str, timeout: float) -> None:
    """Release only the unique lock held by the worker that was just stopped."""
    lock = RunLock(state, run_id, timeout)
    with lock._serialize():
        try:
            payload = json.loads(lock.path.read_text(encoding="utf-8"))
            if payload.get("run_id") == run_id:
                lock.path.unlink()
        except (OSError, ValueError, AttributeError):
            pass


def _run_worker(root: Path, state: Path, selection: list[str], deadline: float) -> dict[str, Any]:
    run_id = uuid.uuid4().hex[:16]
    if state.resolve().is_relative_to(root.resolve()):
        raise ValueError("worker state must be outside the target")
    state.mkdir(parents=True, exist_ok=True)
    descriptor, filename = tempfile.mkstemp(prefix="check-request-", suffix=".json", dir=state)
    request_file = Path(filename)
    command = [sys.executable, "-m", "encomm_synapse.check", filename]
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(
                {"root": str(root), "state": str(state), "selection": selection, "run_id": run_id},
                stream,
            )
        process = proc.popen(
            command,
            long_job=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
            start_new_session=os.name != "nt",
        )
        try:
            output, _errors = process.communicate(timeout=max(0.001, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            process.communicate()
            _remove_stopped_lock(state, run_id, load_config(state).timeout_s)
            return {"error": "check timed out", "run_id": run_id}
    finally:
        request_file.unlink(missing_ok=True)
    if process.returncode != 0:
        return {"error": "test worker failed", "run_id": run_id}
    try:
        value = json.loads(output)
    except ValueError:
        return {"error": "test worker returned invalid output", "run_id": run_id}
    return value if isinstance(value, dict) else {"error": "test worker returned invalid output"}


def _check(
    root: Path, state: Path, since_seq: int | None = None, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    """Settle the watcher, run affected tests and return a conservative verdict."""
    root, state = root.resolve(), state.resolve()
    if not root.is_dir() or state.is_relative_to(root):
        return {"verdict": "unknown", "reason": "invalid target or state directory", "problems": []}
    if timeout <= 0 or (since_seq is not None and since_seq < 0):
        return {"verdict": "unknown", "reason": "invalid timeout or sequence", "problems": []}
    deadline = time.monotonic() + timeout
    try:
        signature = _settle(root, state, deadline)
        with Store(db_path(state)) as store:
            since = store.last_check_seq() if since_seq is None else since_seq
            through = store.latest_seq()
            events = store.events_since(since)
        if since > through:
            return {
                "verdict": "unknown",
                "reason": "sequence is ahead of the event log",
                "problems": [],
                "since": since,
            }
        from encomm_synapse.checks.runner import run as run_checks

        while True:
            try:
                check_result = run_checks(
                    root, state, timeout=max(0.0, deadline - time.monotonic())
                )
                break
            except RunBusyError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("check timed out before static checks") from None
                time.sleep(min(POLL_S, max(0.0, deadline - time.monotonic())))
        static_problems = [
            problem
            for problem in problems(state, root)
            if problem["kind"] == "static_error" and problem["diagnostic"]["first_seq"] > since
        ]
        incomplete = any(not info.get("complete") for info in check_result["checkers"].values())
        if incomplete and not static_problems:
            return {
                "verdict": "unknown",
                "reason": "static checks did not complete",
                "problems": [],
                "since": since,
            }
        changed = sorted(
            {
                str(change["id"])
                for event in events
                if event.type == "node.changed"
                for change in event.payload.get("changes", [])
                if isinstance(change, dict) and isinstance(change.get("id"), str)
            }
        )
        selection = select_tests(state, changed)
        if not selection.test_ids:
            if static_problems:
                return {
                    "verdict": "broken",
                    "problems": static_problems,
                    "since": since,
                    "through": through,
                    "selection": [],
                }
            return {
                "verdict": "unknown",
                "reason": "no tests selected",
                "problems": [],
                "since": since,
                "selection": [],
            }
        config = load_config(state)
        adapters = [adapter for adapter in detect_adapters(root, config) if adapter.available]
        if not adapters or any(adapter.name == "custom" for adapter in adapters):
            return {
                "verdict": "unknown",
                "reason": "selective runner unavailable",
                "problems": [],
                "since": since,
                "selection": selection.test_ids,
            }
        if len(selection.test_ids) > MAX_AUTO_TESTS or (
            current_test_state(state).known_tests > MAX_AUTO_TESTS
            and any(
                all(not item for item in selection_args(adapter.name, selection.test_ids))
                for adapter in adapters
            )
        ):
            return {
                "verdict": "unknown",
                "reason": "test selection exceeds the cap",
                "problems": [],
                "since": since,
                "selection": selection.test_ids,
            }
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("check timed out before tests started")
            run = _run_worker(root, state, selection.test_ids, deadline)
            if not run.get("busy"):
                break
            time.sleep(min(POLL_S, max(0.0, deadline - time.monotonic())))
        if run.get("error"):
            return {
                "verdict": "unknown",
                "reason": run["error"],
                "problems": [],
                "since": since,
                "selection": selection.test_ids,
            }
        if run.get("totals", {}).get("tests", 0) > MAX_AUTO_TESTS:
            return {
                "verdict": "unknown",
                "reason": "test run exceeds the cap",
                "problems": [],
                "since": since,
                "selection": selection.test_ids,
            }
        if (
            time.monotonic() >= deadline
            or _signature(root, deadline) != signature
            or _node_seq(state) > through
        ):
            return {
                "verdict": "unknown",
                "reason": "files changed or the check timed out during tests",
                "problems": [],
                "since": since,
                "selection": selection.test_ids,
            }
        with Store(db_path(state)) as store:
            statuses = store.test_statuses_for_run(str(run["run_id"]))
        if any(
            statuses.get(test) not in {"passed", "failed", "error"} for test in selection.test_ids
        ):
            return {
                "verdict": "unknown",
                "reason": "selected tests did not all report results",
                "problems": [],
                "since": since,
                "selection": selection.test_ids,
            }
        triaged = triage_failures(state, root)
        reported = set(run.get("failed_ids", [])) & set(selection.test_ids)
        known_failures = {str(item["test_id"]) for item in triaged}
        if reported - known_failures or any(statuses.get(test) == "passed" for test in reported):
            return {
                "verdict": "unknown",
                "reason": "a selected failure was hidden by another test result",
                "problems": [],
                "since": since,
                "selection": selection.test_ids,
            }
        if any(
            item["test_id"] in selection.test_ids and item["triage"] == "environment"
            for item in triaged
        ):
            return {
                "verdict": "unknown",
                "reason": "selected tests failed because of the environment",
                "problems": [],
                "since": since,
                "selection": selection.test_ids,
            }
        bad = {
            str(item["test_id"])
            for item in triaged
            if item["test_id"] in selection.test_ids
            and item["triage"] in {"regression", "new_test"}
        }
        grouped = [
            problem
            for problem in problems(state, root)
            if any(test["test_id"] in bad for test in problem["tests"])
        ]
        grouped.extend(static_problems)
        with Store(db_path(state)) as store:
            store.advance_check_seq(through)
        return {
            "verdict": "broken" if bad or static_problems else "clean",
            "problems": grouped,
            "since": since,
            "through": through,
            "selection": selection.test_ids,
            "run_id": run["run_id"],
        }
    except (OSError, sqlite3.Error, TimeoutError, RuntimeError, ValueError):
        return {
            "verdict": "unknown",
            "reason": "check could not settle or complete within the timeout",
            "problems": [],
        }


def check(
    root: Path, state: Path, since_seq: int | None = None, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    """Run the bounded check and include runtime errors first observed since its cursor."""
    from encomm_synapse.analysis import untested_changes
    from encomm_synapse.live.runtime import errors

    try:
        resolved_root, resolved_state = root.resolve(), state.resolve()
        if resolved_state.is_relative_to(resolved_root):
            return _check(root, state, since_seq, timeout)
        with Store(db_path(resolved_state)) as store:
            cursor = store.last_check_seq() if since_seq is None else since_seq
        result = _check(root, state, since_seq, timeout)
        result["runtime_errors"] = errors(resolved_state, cursor)
        result["warnings"] = [
            {"kind": "untested", "node_id": node["id"], "message": "Changed but untested"}
            for node in untested_changes(resolved_state)
        ]
        return result
    except (OSError, sqlite3.Error, ValueError):
        return _check(root, state, since_seq, timeout)


def _worker() -> None:
    """Execute a selected run in a killable child process."""
    try:
        request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        summary = TestRunner(Path(request["root"]), Path(request["state"])).run(
            trigger="check", run_id=request["run_id"], selection=request["selection"]
        )
        result: dict[str, Any] = {
            "run_id": summary.run_id,
            "error": summary.error,
            "totals": summary.totals,
            "failed_ids": [item["test_id"] for item in summary.failures],
        }
    except RunBusyError:
        result = {"busy": True}
    except Exception:
        result = {"error": "test worker failed"}
    print(json.dumps(result))


if __name__ == "__main__":
    _worker()
