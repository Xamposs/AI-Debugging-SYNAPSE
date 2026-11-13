"""Tests for the HTTP API and the static UI."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import encomm_synapse
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.server.app import create_app

FIXTURES = Path(__file__).parent / "fixtures"
FORCE_GRAPH_SHA256 = "f59db59ba92ff5a76ed93d7a4d77a703b176260e5d9cd29f4f8eb4f6c369a629"


def _snapshot(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_small", root)
    state = tmp_path / "state"
    Indexer(root, state).index()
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


def test_index_html_and_static_assets(client: TestClient) -> None:
    index = client.get("/")
    assert index.status_code == 200
    assert "force-graph.min.js" in index.text

    vendor = client.get("/static/vendor/force-graph.min.js")
    assert vendor.status_code == 200
    assert hashlib.sha256(vendor.content).hexdigest() == FORCE_GRAPH_SHA256


def test_target_repository_is_never_modified(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_small", root)
    state = tmp_path / "state"
    Indexer(root, state).index()
    before = _snapshot(root)

    with TestClient(create_app(root, state)) as test_client:
        test_client.get("/api/graph")
        test_client.get("/api/node/pkg/store.py::Store.put")
        test_client.get("/")
        test_client.get("/static/vendor/force-graph.min.js")

    assert _snapshot(root) == before
