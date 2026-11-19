"""The Live feed shows recent events as sentences, newest first."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from encomm_synapse.feed import feed
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.model import Event
from encomm_synapse.paths import db_path
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


def _event(seq: int, kind: str, payload: dict[str, object]) -> Event:
    return Event(seq=seq, ts="2026-11-19T10:00:00+00:00", type=kind, payload=payload)


def test_runs_checks_and_changes_become_rows() -> None:
    totals = {"tests": 38, "passed": 37, "failed": 1, "errors": 0, "skipped": 0}
    rows = feed(
        [
            _event(1, "node.changed", {"changes": [{"id": "a.py::f", "change": "modified"}]}),
            _event(2, "test.run.finished", {"trigger": "full", "totals": totals}),
            _event(
                3,
                "test.run.finished",
                {"trigger": "full", "stopped": "time_limit", "totals": {"tests": 1412}},
            ),
            _event(
                4,
                "checks.finished",
                {"checkers": {"ruff": {"complete": True, "new": [1], "fixed": []}}},
            ),
            _event(5, "test.run.finished", {"trigger": "flaky-rerun", "totals": totals}),
            _event(6, "graph.indexed", {}),
            _event(7, "diagnosis.finished", {"status": "agreed_verified", "root_cause_node": "x"}),
        ]
    )
    texts = [row.get("text") for row in rows]
    assert [row["seq"] for row in rows] == [7, 4, 3, 2, 1]
    assert texts[0] == "Diagnosis agreed verified: x"
    assert texts[1] == "Checks: ruff 1 new, 0 fixed" and rows[1]["tone"] == "error"
    assert texts[2] == "Full suite stopped by its time limit after 1412 tests, 0 failed"
    assert texts[3] == "Full suite: 1 failed of 38"
    assert rows[4]["kind"] == "change" and rows[4]["change"]["id"] == "a.py::f"


def test_could_not_run_only_without_tests() -> None:
    rows = feed([_event(1, "test.run.finished", {"trigger": "full", "error": "pytest not found"})])
    assert rows[0]["text"] == "Full suite could not run: pytest not found"


def test_feed_endpoint_reads_history_and_limits(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        for index in range(5):
            store.append_event(
                "test.run.finished", {"trigger": "full", "totals": {"tests": index + 1}}
            )
    with TestClient(create_app(root, state)) as client:
        rows = client.get("/api/feed", params={"limit": 3}).json()
        assert [row["text"] for row in rows] == [
            "Full suite passed: 5 tests",
            "Full suite passed: 4 tests",
            "Full suite passed: 3 tests",
        ]
        newest = rows[0]["seq"]
        assert client.get("/api/feed", params={"after": newest}).json() == []
        assert "Nothing has happened yet" in client.get("/static/app.js").text
