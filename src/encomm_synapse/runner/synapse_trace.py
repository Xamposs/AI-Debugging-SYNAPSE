"""pytest plugin injected by SYNAPSE: records which functions each test executes."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

_MON = sys.monitoring
_TOOL = _MON.COVERAGE_ID
_hits: dict[str, set[tuple[str, int]]] = {}
_current: set[tuple[str, int]] | None = None


def _on_start(code: Any, offset: int) -> Any:
    if _current is not None:
        _current.add((code.co_filename, code.co_firstlineno))
    return _MON.DISABLE


def pytest_configure(config: Any) -> None:
    _MON.use_tool_id(_TOOL, "synapse")
    _MON.register_callback(_TOOL, _MON.events.PY_START, _on_start)
    _MON.set_events(_TOOL, _MON.events.PY_START)


def pytest_runtest_protocol(item: Any, nextitem: Any) -> None:
    global _current
    _current = _hits.setdefault(item.nodeid, set())
    _MON.restart_events()


def pytest_runtest_logfinish(nodeid: str, location: Any) -> None:
    global _current
    _current = None


def pytest_unconfigure(config: Any) -> None:
    _MON.set_events(_TOOL, 0)
    _MON.free_tool_id(_TOOL)
    out = os.environ.get("SYNAPSE_TRACE_OUT")
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump({k: sorted(v) for k, v in _hits.items()}, f)
