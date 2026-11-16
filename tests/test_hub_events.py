"""Cross-project hub notifications and origin protection."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from encomm_synapse.paths import db_path
from encomm_synapse.projects import ProjectRegistry
from encomm_synapse.server import hub, hub_events
from encomm_synapse.store import Store


def test_hub_stream_and_preferences(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config"
    registry = ProjectRegistry(config)
    projects = []
    for name in ("first", "second"):
        root = tmp_path / name
        root.mkdir()
        project = registry.add(root)
        projects.append(project)
        with Store(db_path(config / project.id)):
            pass

    class EmptyIndexer:
        def __init__(self, root: Path, state: Path) -> None:
            pass

        def index(self) -> None:
            pass

    monkeypatch.setattr(hub, "Indexer", EmptyIndexer)
    monkeypatch.setattr(hub_events, "problems", lambda state, root: [])
    app = hub.create_hub_app(config, watch=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                "ws://127.0.0.1:8765/api/hub/events", headers={"origin": "http://evil.example"}
            ),
        ):
            pass
        assert (
            client.get(
                "/api/hub/notifications", headers={"origin": "http://evil.example"}
            ).status_code
            == 403
        )
        with client.websocket_connect(
            "ws://127.0.0.1:8765/api/hub/events", headers={"origin": "http://127.0.0.1:8765"}
        ) as socket:
            assert socket.receive_json() == {"type": "count", "count": 0}
            settings = {"regression": True, "static": False, "runtime": True, "diagnosis": True}
            assert client.put("/api/hub/notifications", json=settings).json() == settings
            for project in projects:
                with Store(db_path(config / project.id)) as store:
                    store.append_event(
                        "checks.finished",
                        {"checkers": {"x": {"new": [{"severity": "error", "message": "ignored"}]}}},
                    )
                    store.append_event(
                        "problems.updated", {"problems": [{"id": project.id, "kind": "regression"}]}
                    )
            received: list[dict[str, Any]] = [socket.receive_json(), socket.receive_json()]
            assert {item["project_name"] for item in received} == {"first", "second"}
            assert all(
                item["kind"] == "regression" and item["problem_id"] == item["project_id"]
                for item in received
            )
            with Store(db_path(config / projects[0].id)) as store:
                store.append_event(
                    "problems.updated", {"problems": [{"id": projects[0].id, "kind": "regression"}]}
                )
                store.append_event("runtime.error", {"signature": "abc", "message": "boom"})
            assert socket.receive_json()["kind"] == "runtime"
