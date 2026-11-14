"""Tests for the trusted-host and strict same-origin rules."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from encomm_synapse import cli
from encomm_synapse.server.app import create_app

BASE = "http://127.0.0.1:8765"
HOSTS = ["127.0.0.1", "localhost"]


def test_serve_app_factory_uses_the_allowed_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("small\n", encoding="utf-8")
    captured: dict[str, Any] = {}

    def fake_run(app: Any, host: str, port: int) -> None:
        captured["app"] = app
        captured["host"] = host
        captured["port"] = port

    monkeypatch.setattr(uvicorn, "run", fake_run)

    cli._serve(root, tmp_path / "state", 8765, index_first=False, watch=False)

    app = captured["app"]
    assert captured["host"] == "127.0.0.1"
    with TestClient(app, base_url="http://evil.example") as foreign:
        assert foreign.get("/api/health").status_code == 400
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/api/health").status_code == 200


def test_cross_port_origin_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    app = create_app(root, tmp_path / "state", allowed_hosts=HOSTS)

    with TestClient(app, base_url=BASE) as client:
        refused = client.post("/api/tests/run", headers={"Origin": "http://localhost:8765"})
        assert refused.status_code == 403
        allowed = client.post("/api/tests/run", headers={"Origin": BASE})
        assert allowed.status_code == 400
        assert allowed.json()["detail"] == "no test runner detected; set a command"
