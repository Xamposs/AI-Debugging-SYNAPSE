"""Timeline history and API preserve the problem snapshot of each run."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from encomm_synapse.paths import db_path
from encomm_synapse.runs import run_history
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


def test_run_history_keeps_preceding_changes_and_snapshots(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    with Store(db_path(state)) as store:
        store.append_event("test.run.started", {"run_id": "first", "trigger": "manual"})
        store.append_event("test.run.finished", {"run_id": "first", "totals": {"passed": 1}})
        store.append_event("problems.updated", {"run_id": "first", "problems": [], "flaky": []})
        change = store.append_event(
            "node.changed", {"changes": [{"id": "calc.py::add", "change": "modified"}]}
        )
        store.append_event("test.run.started", {"run_id": "second", "trigger": "auto"})
        store.append_event("test.run.finished", {"run_id": "second", "totals": {"failed": 1}})
        store.append_event(
            "problems.updated",
            {
                "run_id": "second",
                "problems": [{"id": "p", "kind": "regression", "tests": [{"test_id": "t"}]}],
                "flaky": [],
            },
        )
    history = run_history(state)
    assert [run["run_id"] for run in history] == ["second", "first"]
    assert history[0]["problems_count"] == 1
    assert history[0]["failures"] == [{"test_id": "t"}]
    assert history[0]["changes"][0]["seq"] == change.seq
    assert history[1]["problems_count"] == 0
    assert history[1]["changes"] == []
    with TestClient(create_app(root, state)) as client:
        assert client.get("/api/runs", params={"limit": 1}).json() == history[:1]
        assert client.get("/api/runs", params={"limit": 0}).json() == []


def test_old_runs_do_not_claim_a_problem_count(tmp_path: Path) -> None:
    state = tmp_path / "state"
    with Store(db_path(state)) as store:
        store.append_event("test.run.started", {"run_id": "old"})
        store.append_event("test.run.finished", {"run_id": "old", "totals": {}})
    assert run_history(state)[0]["problems_count"] is None
