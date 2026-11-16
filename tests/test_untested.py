"""Changed symbols are untested only without coverage or a bounded test path."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from encomm_synapse import check, cli
from encomm_synapse.analysis import untested_changes
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.mcp_server import create_mcp_server
from encomm_synapse.model import Edge
from encomm_synapse.paths import db_path
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


def test_http_coverage_and_static_reachability(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "app.py").write_text(
        "def http_target(): return 1\n"
        "def covered(): return 1\n"
        "def covered_only(): return 1\n"
        "def static(): return 1\n"
        "def untouched(): return 1\n"
        + "".join(f"def chain_{number}(): return 1\n" for number in range(7)),
        encoding="utf-8",
    )
    (root / "tests/test_app.py").write_text("def test_app(): pass\n", encoding="utf-8")
    Indexer(root, state).index()
    test_id = "tests/test_app.py::test_app"
    with Store(db_path(state)) as store:
        store.add_edges(
            [
                Edge(src=test_id, dst="app.py::http_target", kind="http", confidence=0.9),
                Edge(src=test_id, dst="app.py::static", kind="calls", confidence=0.9),
                Edge(src=test_id, dst="app.py::covered", kind="references", confidence=0.9),
                Edge(src=test_id, dst="app.py::chain_0", kind="calls", confidence=0.9),
                *[
                    Edge(
                        src=f"app.py::chain_{number}",
                        dst=f"app.py::chain_{number + 1}",
                        kind="calls",
                        confidence=0.9,
                    )
                    for number in range(6)
                ],
            ]
        )
        store.replace_coverage({test_id: ["app.py::covered", "app.py::covered_only"]})
        store.replace_coverage({"missing.py::test_missing": ["app.py::untouched"]})
        store.append_event(
            "node.changed",
            {
                "changes": [
                    {"id": "app.py::" + name, "change": "modified"}
                    for name in (
                        "http_target",
                        "covered",
                        "covered_only",
                        "static",
                        "untouched",
                        "chain_5",
                        "chain_6",
                    )
                ]
            },
        )
    assert [item["id"] for item in untested_changes(state)] == [
        "app.py::chain_6",
        "app.py::untouched",
    ]


def test_watcher_publishes_persistent_untested_changes_and_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    source = root / "app.py"
    source.write_text("def existing(): return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    source.write_text("def existing(): return 1\n\ndef added(): return 2\n", encoding="utf-8")
    live = LiveIndexer(root, state)
    live.run_once()
    expected = [{"id": "app.py::added", "path": "app.py", "kind": "function"}]
    with Store(db_path(state)) as store:
        event = store.latest_event("untested.updated")
    assert event is not None and event.payload["nodes"] == expected
    live.run_once()
    with Store(db_path(state)) as store:
        again = store.latest_event("untested.updated")
    assert again is not None and again.seq > event.seq and again.payload["nodes"] == expected

    with TestClient(create_app(root, state)) as client:
        assert client.get("/api/untested").json() == expected
    server: Any = create_mcp_server(root, state, enable_gate=True)
    assert (
        asyncio.run(server.call_tool("synapse_untested", {})).structured_content["nodes"]
        == expected
    )
    monkeypatch.setattr(
        check, "_check", lambda *_args, **_kwargs: {"verdict": "clean", "problems": []}
    )
    result = check.check(root, state)
    assert result["verdict"] == "clean"
    assert result["warnings"][0]["node_id"] == "app.py::added"
    assert cli.main(["check", str(root), "--state-dir", str(state)]) == 0
    assert "warning: Changed but untested: app.py::added" in capsys.readouterr().out

    (root / "tests").mkdir()
    (root / "tests/test_new.py").write_text("def test_it(): pass\n", encoding="utf-8")
    live.run_once()
    with Store(db_path(state)) as store:
        store.replace_coverage({"tests/test_new.py::test_it": ["app.py::added"]})
    live.run_once()
    with Store(db_path(state)) as store:
        after = store.latest_event("untested.updated")
    assert after is not None and after.payload["nodes"] == []
