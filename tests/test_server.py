"""Tests for the HTTP API, the event stream and the static UI."""

from __future__ import annotations

import hashlib
import shutil
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import encomm_synapse
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.model import NodeChange
from encomm_synapse.paths import db_path
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
FORCE_GRAPH_SHA256 = "f59db59ba92ff5a76ed93d7a4d77a703b176260e5d9cd29f4f8eb4f6c369a629"


def _snapshot(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.fixture()
def repo(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_small", root)
    state = tmp_path / "state"
    Indexer(root, state).index()
    return root, state


@pytest.fixture()
def client(repo: tuple[Path, Path]) -> Iterator[TestClient]:
    root, state = repo
    with TestClient(create_app(root, state)) as test_client:
        yield test_client


def test_health(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": encomm_synapse.__version__}


def test_graph_endpoint(client: TestClient) -> None:
    response = client.get("/api/graph")
    assert response.status_code == 200
    payload = response.json()
    assert len(payload["nodes"]) == 12
    assert len(payload["links"]) == 14
    assert all("degree" in node for node in payload["nodes"])
    by_id = {node["id"]: node for node in payload["nodes"]}
    assert by_id["pkg/store.py::Store.put"]["degree"] == 2
    assert payload["summary"]["nodes"] == 12


def test_node_detail(client: TestClient) -> None:
    response = client.get("/api/node/pkg/store.py::Store.put")
    assert response.status_code == 200
    payload = response.json()
    assert payload["node"]["id"] == "pkg/store.py::Store.put"
    assert payload["snippet"].startswith("    def put(")
    calls = [edge for edge in payload["incoming"] if edge["kind"] == "calls"]
    assert len(calls) == 1
    assert calls[0]["src"] == "pkg/service.py::run"


def test_unknown_node_is_404(client: TestClient) -> None:
    assert client.get("/api/node/does/not::exist").status_code == 404


def test_events_endpoint(client: TestClient) -> None:
    response = client.get("/api/events", params={"after": 0})
    assert response.status_code == 200
    events = response.json()
    assert [event["type"] for event in events] == ["graph.indexed"]
    assert events[0]["seq"] >= 1
    assert client.get("/api/events", params={"after": events[0]["seq"]}).json() == []


def test_websocket_sends_existing_and_live_events(
    client: TestClient, repo: tuple[Path, Path]
) -> None:
    _root, state = repo
    with client.websocket_connect("/ws?after=0") as websocket:
        first = websocket.receive_json()
        assert first["type"] == "graph.indexed"

        with Store(db_path(state)) as store:
            store.append_event("test.ping", {"ok": True})

        started = time.monotonic()
        second = websocket.receive_json()
        assert time.monotonic() - started < 3.0
        assert second["type"] == "test.ping"
        assert second["payload"] == {"ok": True}


def test_index_html_and_static_assets(client: TestClient) -> None:
    index = client.get("/")
    assert index.status_code == 200
    assert "SYNAPSE" in index.text
    assert "static/app.js" in index.text
    assert "force-graph.min.js" not in index.text

    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "requestAnimationFrame" in script.text
    assert client.get("/static/styles.css").status_code == 200

    vendor = client.get("/static/vendor/force-graph.min.js")
    assert vendor.status_code == 200
    assert hashlib.sha256(vendor.content).hexdigest() == FORCE_GRAPH_SHA256


def test_target_repository_is_never_modified(repo: tuple[Path, Path]) -> None:
    root, state = repo
    before = _snapshot(root)

    with TestClient(create_app(root, state)) as test_client:
        test_client.get("/api/graph")
        test_client.get("/api/node/pkg/store.py::Store.put")
        test_client.get("/")
        test_client.get("/static/vendor/force-graph.min.js")

    assert _snapshot(root) == before


def test_second_run_while_active_is_409(repo: tuple[Path, Path]) -> None:
    root, state = repo
    with TestClient(create_app(root, state)) as client:
        saved = client.put(
            "/api/tests/config",
            json={"command": ["{python}", "-c", "import time; time.sleep(3)"], "auto_run": False},
        )
        assert saved.status_code == 200
        assert client.post("/api/tests/run").status_code == 202
        assert client.post("/api/tests/run").status_code == 409


def test_run_without_an_adapter_is_400(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    with TestClient(create_app(root, tmp_path / "state")) as client:
        response = client.post("/api/tests/run")
        assert response.status_code == 400
        assert response.json()["detail"] == "no test runner detected; set a command"


def test_tests_config_round_trip(repo: tuple[Path, Path]) -> None:
    root, state = repo
    command = [sys.executable, "-c", "pass"]
    with TestClient(create_app(root, state)) as client:
        saved = client.put("/api/tests/config", json={"command": command, "auto_run": True})
        assert saved.status_code == 200
        payload = saved.json()
        assert payload["adapter"] == "custom"
        assert payload["command"] == command
        assert payload["auto_run"] is True

        status = client.get("/api/tests/status").json()
        assert status["adapter"] == "custom"
        assert status["command"] == command
        assert status["auto_run"] is True

        cleared = client.put("/api/tests/config", json={"command": None, "auto_run": False})
        assert cleared.json()["adapter"] == "pytest"
        assert cleared.json()["auto_run"] is False


def test_auto_run_after_change_runs_only_the_selection(tmp_path: Path) -> None:
    root = tmp_path / "work" / "py_failing"
    shutil.copytree(FIXTURES / "py_failing", root)
    state = tmp_path / "state"
    Indexer(root, state).index()
    live = LiveIndexer(root, state)

    with TestClient(create_app(root, state, live)) as client:
        assert client.get("/api/tests/status").json()["auto_run"] is True
        handler = live.on_changes
        assert handler is not None
        handler(
            [
                NodeChange(
                    id="calc/api.py::average",
                    change="modified",
                    kind="function",
                    path="calc/api.py",
                )
            ]
        )
        deadline = time.monotonic() + 30
        started: list[dict[str, object]] = []
        finished: list[dict[str, object]] = []
        while time.monotonic() < deadline and not finished:
            with Store(db_path(state)) as store:
                events = store.events_since(0)
            started = [event.payload for event in events if event.type == "test.run.started"]
            finished = [event.payload for event in events if event.type == "test.run.finished"]
            if not finished:
                time.sleep(0.2)

    assert started, "the auto run never started"
    assert started[-1]["trigger"] == "auto"
    assert started[-1]["selection"] == ["tests/test_calc.py::test_average"]
    assert finished, "the auto run never finished"
    assert finished[-1]["totals"] == {
        "tests": 1,
        "passed": 1,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
    }


def test_current_failures_drop_when_test_file_is_deleted(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_failing", root)
    state = tmp_path / "state"
    Indexer(root, state).index()
    TestRunner(root, state).run()
    with TestClient(create_app(root, state)) as client:
        status = client.get("/api/tests/status").json()
        assert (status["failing"], status["known_tests"]) == (1, 3)
        assert len(client.get("/api/tests/failures").json()) == 1
        (root / "tests" / "test_calc.py").unlink()
        Indexer(root, state).index()
        status = client.get("/api/tests/status").json()
        assert (status["failing"], status["known_tests"]) == (0, 0)
        assert client.get("/api/tests/failures").json() == []
