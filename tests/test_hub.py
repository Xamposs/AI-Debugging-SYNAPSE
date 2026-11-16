"""Tests for the projects hub: mounted maps, folder browser and watchers."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from fastapi.testclient import TestClient

from encomm_synapse.paths import db_path, target_id
from encomm_synapse.server.hub import create_hub_app
from encomm_synapse.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "http://127.0.0.1:8765"
TIMEOUT_S = 20.0


def _copy(name: str, tmp_path: Path) -> Path:
    root = tmp_path / "work" / name
    shutil.copytree(FIXTURES / name, root)
    return root


def _add(client: TestClient, root: Path) -> str:
    response = client.post("/api/projects", json={"path": str(root)})
    assert response.status_code in (200, 202)
    project_id = str(response.json()["id"])
    _wait_ready(client, project_id)
    return project_id


def _wait_ready(client: TestClient, project_id: str, timeout: float = TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get(f"/api/projects/{project_id}/status").json()["status"]
        if status == "ready":
            return
        assert status in ("idle", "indexing")
        time.sleep(0.1)
    raise AssertionError(f"project {project_id} never became ready")


def _wait_watching(client: TestClient, project_id: str, timeout: float = TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        projects = client.get("/api/projects").json()
        for project in projects:
            if project["id"] == project_id and project["watching"]:
                return
        time.sleep(0.1)
    raise AssertionError(f"project {project_id} never started watching")


def _node_changed(state_dir: Path) -> list[dict[str, object]]:
    with Store(db_path(state_dir)) as store:
        return [
            event.model_dump() for event in store.events_since(0) if event.type == "node.changed"
        ]


def test_two_projects_have_independent_maps(tmp_path: Path) -> None:
    py_root = _copy("py_small", tmp_path)
    ts_root = _copy("ts_small", tmp_path)
    config = tmp_path / "config"

    with TestClient(create_hub_app(config, watch=False), base_url=BASE) as client:
        py_id = _add(client, py_root)
        ts_id = _add(client, ts_root)
        assert (py_id, ts_id) == (target_id(py_root), target_id(ts_root))

        py_files = {
            node["id"]
            for node in client.get(f"/p/{py_id}/api/view", params={"level": "files"}).json()[
                "nodes"
            ]
        }
        ts_files = {
            node["id"]
            for node in client.get(f"/p/{ts_id}/api/view", params={"level": "files"}).json()[
                "nodes"
            ]
        }
        assert "pkg/service.py" in py_files
        assert "src/main.ts" in ts_files
        assert py_files.isdisjoint(ts_files)

        projects = client.get("/api/projects").json()
        assert [project["id"] for project in projects] == [py_id, ts_id]
        assert all(project["exists"] for project in projects)
        assert all(project["status"] == "ready" for project in projects)
        assert all(project["files"] > 0 and project["symbols"] > 0 for project in projects)
        assert all(project["indexed_at"] for project in projects)
        assert all(project["watching"] is False for project in projects)

    assert (config / py_id / "synapse.db").is_file()
    assert (config / ts_id / "synapse.db").is_file()


def test_folder_browser_and_unknown_delete(tmp_path: Path) -> None:
    with TestClient(create_hub_app(tmp_path / "config", watch=False), base_url=BASE) as client:
        missing = client.get("/api/fs/list", params={"path": str(tmp_path / "missing")})
        assert missing.status_code == 400
        assert client.delete("/api/projects/0000000000000000").status_code == 404
        assert client.get("/api/projects/0000000000000000/status").status_code == 404


def test_hub_page_and_assets_are_served(tmp_path: Path) -> None:
    with TestClient(create_hub_app(tmp_path / "config", watch=False), base_url=BASE) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "static/hub.js" in page.text
        assert "static/styles.css" in page.text
        assert client.get("/static/hub.js").status_code == 200
        assert client.get("/static/hub.html").status_code == 200


def test_watcher_only_touches_its_own_store(tmp_path: Path) -> None:
    py_root = _copy("py_small", tmp_path)
    ts_root = _copy("ts_small", tmp_path)
    config = tmp_path / "config"

    with TestClient(create_hub_app(config), base_url=BASE) as client:
        py_id = _add(client, py_root)
        ts_id = _add(client, ts_root)
        _wait_watching(client, py_id)
        _wait_watching(client, ts_id)

        service = py_root / "pkg" / "store.py"
        data = service.read_bytes()
        old = b"self.items[key] = normalize(value)\n"
        assert data.count(old) == 1
        service.write_bytes(data.replace(old, b"self.items[key] = normalize(value) + 0\n"))

        deadline = time.monotonic() + 15.0
        events: list[dict[str, object]] = []
        while time.monotonic() < deadline and not events:
            events = _node_changed(config / py_id)
            time.sleep(0.1)

        assert events
        assert _node_changed(config / ts_id) == []


def test_setup_uses_project_registration_without_writing_project(tmp_path: Path) -> None:
    from encomm_synapse.doctor import _mcp_registration
    from encomm_synapse.projects import ProjectRegistry

    root = tmp_path / "project"
    root.mkdir()
    config = tmp_path / "config"
    project = ProjectRegistry(config).add(root)
    with TestClient(create_hub_app(config, watch=False), base_url=BASE) as client:
        response = client.get(f"/api/projects/{project.id}/setup")
        assert response.status_code == 200
        assert response.json()["mcp"] == _mcp_registration(root)
        assert "synapse_check" in response.json()["instructions"]
        assert (
            client.get(
                f"/api/projects/{project.id}/setup", headers={"origin": "http://evil.example"}
            ).status_code
            == 403
        )
        assert client.get("/api/projects/0000000000000000/setup").status_code == 404
        assert "Get started in three steps" in client.get("/").text
    assert list(root.iterdir()) == []
