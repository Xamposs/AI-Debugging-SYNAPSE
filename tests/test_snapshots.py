"""Snapshot persistence, pruning, and change diffs."""

from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

from fastapi.testclient import TestClient

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.live.snapshots import change_diff, prune_blobs, put_blob
from encomm_synapse.paths import db_path
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def test_blob_deduplication_and_pruning(tmp_path: Path) -> None:
    state = tmp_path / "state"
    first = put_blob(state, b"old contents")
    assert put_blob(state, b"old contents") == first
    second = put_blob(state, b"middle contents")
    third = put_blob(state, b"current contents")
    assert len(list((state / "blobs").iterdir())) == 3
    with Store(db_path(state)) as store:
        for digest in (first, second, third):
            event = store.append_event("graph.indexed", {})
            store.add_file_versions(event.seq, {"example.py": digest})
    (state / "state.json").write_text(json.dumps({"blob_max_bytes": 0}), encoding="utf-8")
    prune_blobs(state, keep_changes=1)
    assert not (state / "blobs" / first).exists()
    assert (state / "blobs" / second).exists()
    assert (state / "blobs" / third).exists()


def test_node_diff_and_endpoint(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(FIXTURES / "py_small", root)
    Indexer(root, state).index()
    path = root / "pkg" / "store.py"
    path.write_bytes(path.read_bytes().replace(b"normalize(value)\n", b"normalize(value) + 0\n"))
    LiveIndexer(root, state).run_once()
    with Store(db_path(state)) as store:
        event = store.latest_event("node.changed")
        assert event is not None
        versions = [row for row in store.file_versions() if row[1] == "pkg/store.py"]
        assert versions[-1][0] == event.seq
        changes = event.payload["changes"]
        assert len(changes) == 1
        change = changes[0]
        assert change["before_sha"] != change["after_sha"]
        seq = event.seq
    diff = change_diff(state, seq, change["id"])
    assert "-        self.items[key] = normalize(value)" in diff
    assert "+        self.items[key] = normalize(value) + 0" in diff
    assert "def normalize" not in diff
    with TestClient(create_app(root, state)) as client:
        response = client.get(f"/api/changes/{seq}/diff", params={"node_id": change["id"]})
        assert response.status_code == 200
        assert response.text == diff
        assert client.get("/api/changes/99999/diff").status_code == 404
    (state / "blobs" / change["before_sha"]).unlink()
    assert "pruned or is unavailable" in change_diff(state, seq)


def test_initial_versions_share_index_event_without_extra_events(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(FIXTURES / "py_small", root)
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        events = store.events_since(0)
        versions = store.file_versions()
    assert [event.type for event in events] == ["graph.indexed"]
    assert {seq for seq, _, _ in versions} == {events[0].seq}
    assert {path for _, path, _ in versions} == {
        "pkg/__init__.py",
        "pkg/service.py",
        "pkg/store.py",
        "tests/test_service.py",
    }


def test_non_graph_text_and_deletion_are_snapshotted(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(FIXTURES / "py_small", root)
    note = root / "README.md"
    note.write_text("first\n", encoding="utf-8")
    Indexer(root, state).index()
    note.write_text("second\n", encoding="utf-8")
    Indexer(root, state).index()
    note.unlink()
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        versions = [item for item in store.file_versions() if item[1] == "README.md"]
        events = store.events_since(0)
    assert len(versions) == 3
    assert versions[0][2] != versions[1][2]
    assert versions[2][2] is None
    assert [event.type for event in events] == ["graph.indexed"] * 3


def test_index_lock_covers_the_watcher_callback(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(FIXTURES / "py_small", root)
    entered, release, second_done = threading.Event(), threading.Event(), threading.Event()
    first = Indexer(root, state)

    def callback(_changes: object, _seq: int | None) -> None:
        entered.set()
        assert release.wait(10)

    first.on_indexed = callback
    thread1 = threading.Thread(target=first.index_with_changes)

    def second_index() -> None:
        Indexer(root, state).index()
        second_done.set()

    thread2 = threading.Thread(target=second_index)
    thread1.start()
    try:
        assert entered.wait(10)
        thread2.start()
        assert not second_done.wait(0.2)
    finally:
        release.set()
        thread1.join(timeout=10)
        if thread2.ident is not None:
            thread2.join(timeout=10)
    assert second_done.is_set()
