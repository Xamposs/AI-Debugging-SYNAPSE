"""Track project-owned child processes so hub shutdown can stop their trees."""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Any

from encomm_synapse import proc

_lock = threading.Lock()
_children: dict[subprocess.Popen[Any], Path] = {}
_closed: set[Path] = set()


def reopen(root: Path) -> None:
    with _lock:
        _closed.discard(root.resolve())


def register(process: subprocess.Popen[Any], state: Path) -> None:
    state = state.resolve()
    with _lock:
        stopped = any(state.is_relative_to(root) for root in _closed)
        if not stopped:
            _children[process] = state
    if stopped:
        from encomm_synapse.runner.run import _kill_tree

        _kill_tree(process)


def unregister(process: subprocess.Popen[Any]) -> None:
    with _lock:
        _children.pop(process, None)


def cancel(root: Path) -> None:
    root = root.resolve()
    with _lock:
        _closed.add(root)
        children = [process for process, state in _children.items() if state.is_relative_to(root)]

    def stop(process: subprocess.Popen[Any]) -> None:
        from encomm_synapse.runner.run import _kill_tree

        if process.poll() is None:
            _kill_tree(process)

    for process in children:
        threading.Thread(target=stop, args=(process,), daemon=True).start()


def run(
    command: list[str],
    state: Path,
    *,
    cwd: Path | None = None,
    timeout: float,
    merge_output: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    """Run a tracked process and return its output."""
    process = proc.popen(
        command,
        long_job=True,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_output else subprocess.PIPE,
        start_new_session=os.name != "nt",
    )
    register(process, state)
    try:
        try:
            output, errors = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            from encomm_synapse.runner.run import _kill_tree

            _kill_tree(process)
            process.communicate()
            raise
        return subprocess.CompletedProcess(command, process.returncode, output, errors)
    finally:
        unregister(process)
