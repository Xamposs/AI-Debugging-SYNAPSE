"""Background app endpoint security and lifecycle tests."""

import socket
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse import app_launcher, paths
from encomm_synapse.server.hub import create_hub_app


def test_instance_and_shutdown_guard(tmp_path: Path) -> None:
    stopped: list[bool] = []
    app = create_hub_app(
        tmp_path,
        watch=False,
        instance_token="secret",
        request_shutdown=lambda: stopped.append(True),
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/instance").status_code == 403
        assert (
            client.get("/api/instance", headers={"X-Synapse-Token": "secret"}).json()["app"]
            == "synapse"
        )
        assert (
            client.get(
                "/api/instance",
                headers={"X-Synapse-Token": "secret", "Origin": "http://evil.example"},
            ).status_code
            == 403
        )
        assert client.post("/api/shutdown").status_code == 403
        assert (
            client.post("/api/shutdown", headers={"Origin": "http://evil.example"}).status_code
            == 403
        )
        assert (
            client.post("/api/shutdown", headers={"Origin": "http://127.0.0.1:8765"}).status_code
            == 200
        )
        assert stopped == [True]


def test_background_start_reuses_server_and_skips_occupied_port() -> None:
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        if port == 65535:
            port -= 1
        try:
            assert app_launcher.launch(port, True, "default") == 0
            first = app_launcher.read_instance(paths.default_config_dir())
            assert first is not None
            assert first["port"] != occupied.getsockname()[1]
            assert app_launcher.launch(port, True, "default") == 0
            assert app_launcher.read_instance(paths.default_config_dir()) == first
        finally:
            started = time.monotonic()
            assert app_launcher.stop() == 0
            assert time.monotonic() - started < 1
        deadline = time.monotonic() + 10
        while (paths.default_config_dir() / "hub.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert app_launcher.read_instance(paths.default_config_dir()) is None
        assert not (paths.default_config_dir() / "hub.json").exists()


def test_reused_instance_focuses_existing_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config"
    instance = {"pid": 42, "port": 8765, "token": "secret"}
    focused: list[Path] = []
    opened: list[str] = []
    monkeypatch.setattr(paths, "default_config_dir", lambda: config)
    monkeypatch.setattr(app_launcher, "read_instance", lambda path: instance)

    def focus(path: Path) -> bool:
        focused.append(path)
        return True

    monkeypatch.setattr(app_launcher, "_focus_window", focus)
    monkeypatch.setattr(app_launcher, "open_window", lambda url, browser, path: opened.append(url))
    assert app_launcher.launch(8765, False, "default") == 0
    assert focused == [config]
    assert opened == []
