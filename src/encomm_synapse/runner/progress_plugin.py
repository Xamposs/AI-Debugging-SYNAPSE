"""Small pytest plugin copied to project state to stream completed test reports."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_results: dict[str, dict[str, Any]] = {}
_rank = {"passed": 0, "skipped": 1, "failed": 2, "error": 3}


def _write(value: dict[str, Any]) -> None:
    destination = os.environ.get("SYNAPSE_PROGRESS_OUT")
    if not destination:
        return
    with Path(destination).open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + "\n")


def pytest_collection_finish(session: Any) -> None:
    _write({"type": "collected", "total": len(session.items)})


def pytest_runtest_logstart(nodeid: str, location: Any) -> None:
    _write({"type": "start", "nodeid": nodeid})


def pytest_runtest_logreport(report: Any) -> None:
    if report.when != "call" and not (report.failed or report.skipped):
        return
    status = "error" if report.failed and report.when != "call" else report.outcome
    current = _results.get(report.nodeid)
    if current is None or _rank.get(status, 0) > _rank.get(str(current["status"]), 0):
        _results[report.nodeid] = {
            "status": status,
            "text": str(report.longrepr) if report.failed else "",
            "duration": float(report.duration),
        }


def pytest_runtest_logfinish(nodeid: str, location: Any) -> None:
    result = _results.pop(nodeid, None)
    if result is not None:
        _write({"type": "result", "nodeid": nodeid, **result})
