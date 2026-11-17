"""The hub and project pages expose a consistent route bar."""

from pathlib import Path

from fastapi.testclient import TestClient

from encomm_synapse.server.hub import create_hub_app


def test_navigation_and_loading_state(tmp_path: Path) -> None:
    with TestClient(
        create_hub_app(tmp_path / "config", watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        html = client.get("/").text
        assert "Loading projects" in html
        assert 'id="projects-retry"' in html
        for route in ("#/", "#/setup", "#/models"):
            assert route in html
        assert 'id="project-frame"' in html
        assert client.get("/static/navigation.js").status_code == 200
