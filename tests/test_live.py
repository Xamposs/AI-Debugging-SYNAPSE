"""Tests for the live watcher and node-level change events."""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

import pytest
from watchdog.events import FileClosedEvent, FileClosedNoWriteEvent, FileOpenedEvent

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.live.watcher import _Handler
from encomm_synapse.model import Event, IndexSummary, NodeChange
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
PUT_OLD = b"self.items[key] = normalize(value)\n"
PUT_NEW = b"self.items[key] = normalize(value) + 0\n"
TIMEOUT_S = 15.0


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_small", root)
    return root


def _replace(path: Path, old: bytes, new: bytes) -> None:
    data = path.read_bytes()
    assert data.count(old) == 1
    path.write_bytes(data.replace(old, new))


def _events(state: Path) -> list[Event]:
    with Store(db_path(state)) as store:
        return store.events_since(0)


def _wait_for_changes(state: Path) -> list[Event]:
    deadline = time.monotonic() + TIMEOUT_S
    while time.monotonic() < deadline:
        events = [event for event in _events(state) if event.type == "node.changed"]
        if events:
            return events
        time.sleep(0.1)
    return []


def test_run_once_appends_graph_indexed_then_node_changed(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    state = tmp_path / "state"
    Indexer(root, state).index()

    _replace(root / "pkg" / "store.py", PUT_OLD, PUT_NEW)
    changes = LiveIndexer(root, state).run_once()

    assert [(change.id, change.change) for change in changes] == [
        ("pkg/store.py::Store.put", "modified")
    ]
    events = _events(state)
    assert [event.type for event in events] == [
        "graph.indexed",
        "graph.indexed",
        "node.changed",
        "untested.updated",
    ]
    entries = events[-2].payload["changes"]
    assert all(entry["before_sha"] and entry["after_sha"] for entry in entries)
    assert {
        "changes": [
            {key: entry[key] for key in ("id", "change", "kind", "path")} for entry in entries
        ],
        "changed_files": events[-2].payload["changed_files"],
    } == {
        "changes": [
            {
                "id": "pkg/store.py::Store.put",
                "change": "modified",
                "kind": "method",
                "path": "pkg/store.py",
            }
        ],
        "changed_files": ["pkg/store.py"],
    }


def test_watcher_detects_an_edit(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    state = tmp_path / "state"
    Indexer(root, state).index()
    live = LiveIndexer(root, state, debounce_s=0.2)
    live.start()
    try:
        _replace(root / "pkg" / "store.py", PUT_OLD, PUT_NEW)
        events = _wait_for_changes(state)
    finally:
        live.stop()

    assert events
    entries = events[-1].payload["changes"]
    assert all(entry["before_sha"] and entry["after_sha"] for entry in entries)
    assert [{key: entry[key] for key in ("id", "change", "kind", "path")} for entry in entries] == [
        {
            "id": "pkg/store.py::Store.put",
            "change": "modified",
            "kind": "method",
            "path": "pkg/store.py",
        }
    ]


def test_failed_pass_does_not_stop_the_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _copy(tmp_path)
    state = tmp_path / "state"
    Indexer(root, state).index()
    calls = 0
    real = Indexer.index_with_changes

    def flaky(self: Indexer) -> tuple[IndexSummary, list[NodeChange]]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")
        return real(self)

    monkeypatch.setattr(Indexer, "index_with_changes", flaky)
    live = LiveIndexer(root, state, debounce_s=0.2)
    live.start()
    try:
        _replace(root / "pkg" / "store.py", PUT_OLD, PUT_NEW)
        deadline = time.monotonic() + TIMEOUT_S
        while calls == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert calls >= 1
        _replace(
            root / "pkg" / "store.py",
            PUT_NEW,
            PUT_NEW + b"\n\ndef later() -> int:\n    return 1\n",
        )
        events = _wait_for_changes(state)
    finally:
        live.stop()

    assert events
    assert events[-1].payload["changes"]


def test_cold_start_reports_changes_without_appending_node_changed(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    state = tmp_path / "state"

    changes = LiveIndexer(root, state).run_once()

    assert changes
    assert [event.type for event in _events(state)] == ["graph.indexed", "untested.updated"]


def test_read_events_do_not_wake_watcher(tmp_path: Path) -> None:
    wake = threading.Event()
    handler = _Handler(tmp_path, wake)
    for event in (
        FileOpenedEvent(str(tmp_path / "a.py")),
        FileClosedNoWriteEvent(str(tmp_path / "a.py")),
    ):
        handler.on_any_event(event)
        assert not wake.is_set()
    handler.on_any_event(FileClosedEvent(str(tmp_path / "a.py")))
    assert wake.is_set()


def test_watcher_settles_after_one_edit(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    state = tmp_path / "state"
    Indexer(root, state).index()
    live = LiveIndexer(root, state, debounce_s=0.2)
    passes: list[float] = []
    live.on_pass = lambda: passes.append(time.monotonic())
    live.start()
    try:
        _replace(root / "pkg" / "store.py", PUT_OLD, PUT_NEW)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            time.sleep(0.05)
        assert 1 <= len(passes) <= 2
        settled = len(passes)
        time.sleep(2)
        assert len(passes) == settled
    finally:
        live.stop()
