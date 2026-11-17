"""An occupied event-stream worker must not block the server's event loop."""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.model import Event
from encomm_synapse.paths import db_path
from encomm_synapse.projects import ProjectRegistry
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.server import hub, hub_events
from encomm_synapse.server.app import create_app
from encomm_synapse.server.hub import create_hub_app
from encomm_synapse.server.tests import TestService
from encomm_synapse.store import Store


def _responsive(action: Callable[[], object]) -> None:
    started = time.monotonic()
    action()
    assert time.monotonic() - started < 0.2


def test_project_stream_keeps_loop_responsive_during_db_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    state = tmp_path / "state"
    with Store(db_path(state)):
        pass
    entered = threading.Event()
    release = threading.Event()
    original = Store.events_since

    def stalled(store: Store, after: int) -> list[Event]:
        entered.set()
        assert release.wait(5)
        return original(store, after)

    monkeypatch.setattr(Store, "events_since", stalled)
    with sqlite3.connect(db_path(state)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with (
            TestClient(create_app(root, state)) as client,
            client.websocket_connect("/ws?after=0"),
        ):
            try:
                assert entered.wait(2)
                _responsive(lambda: client.get("/api/health"))
            finally:
                release.set()


def test_hub_stream_keeps_loop_responsive_during_db_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    config = tmp_path / "config"
    project = ProjectRegistry(config).add(root)
    with Store(db_path(config / project.id)):
        pass
    entered = threading.Event()
    release = threading.Event()
    original = hub_events._settings

    def stalled(path: Path) -> hub_events.NotificationSettings:
        entered.set()
        assert release.wait(5)
        return original(path)

    monkeypatch.setattr(hub_events, "_settings", stalled)

    class EmptyIndexer:
        def __init__(self, root: Path, state: Path) -> None:
            pass

        def index(self) -> None:
            pass

    monkeypatch.setattr(hub, "Indexer", EmptyIndexer)
    with sqlite3.connect(db_path(config / project.id)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with (
            TestClient(
                create_hub_app(config, watch=False), base_url="http://127.0.0.1:8765"
            ) as client,
            client.websocket_connect("ws://127.0.0.1:8765/api/hub/events"),
        ):
            try:
                assert entered.wait(2)
                _responsive(lambda: client.get(f"/api/projects/{project.id}/status"))
            finally:
                release.set()


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return False
        try:
            return bool(kernel.WaitForSingleObject(handle, 0) != 0)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_shutdown_stops_running_test_process_tree(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    config = tmp_path / "config"
    project = ProjectRegistry(config).add(root)
    state = config / project.id
    state.mkdir(parents=True)
    pidfile = state / "pids.txt"
    script = (
        "import os, subprocess, sys, time; from pathlib import Path; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "Path(sys.argv[1]).write_text(str(os.getpid()) + ',' + str(p.pid)); time.sleep(60)"
    )
    save_config(state, TestConfig(command=[sys.executable, "-c", script, str(pidfile)]))
    stopped: list[bool] = []
    app = create_hub_app(
        config,
        watch=False,
        instance_token="test-token",
        request_shutdown=lambda: stopped.append(True),
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.post(f"/p/{project.id}/api/tests/run")
        assert response.status_code == 202
        deadline = time.monotonic() + 10
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pidfile.exists()
        pids = [int(pid) for pid in pidfile.read_text().split(",")]
        started = time.monotonic()
        response = client.post("/api/shutdown", headers={"X-Synapse-Token": "test-token"})
        assert response.status_code == 200
        assert time.monotonic() - started < 1
        deadline = time.monotonic() + 5
        while any(_alive(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not any(_alive(pid) for pid in pids)
        assert stopped == [True]


def test_ui_answers_during_five_thousand_result_writes(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    config = tmp_path / "config"
    project = ProjectRegistry(config).add(root)
    state = config / project.id
    with Store(db_path(state)):
        pass
    gate = threading.Event()
    failures: list[Exception] = []

    def write_results() -> None:
        try:
            gate.wait(5)
            with Store(db_path(state)) as store:
                store.set_test_statuses(
                    (f"test-{i}", "passed", "run", "now", None) for i in range(5000)
                )
        except Exception as exc:
            failures.append(exc)

    with TestClient(
        create_hub_app(config, watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        thread = threading.Thread(target=write_results)
        thread.start()
        gate.set()
        while thread.is_alive():
            started = time.monotonic()
            response = client.get("/api/projects")
            assert response.status_code == 200
            assert time.monotonic() - started < 0.5
            started = time.monotonic()
            response = client.get(f"/api/projects/{project.id}/status")
            assert response.status_code == 200
            assert time.monotonic() - started < 0.5
        thread.join()
    assert not failures


def test_database_busy_returns_retry_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    config = tmp_path / "config"
    project = ProjectRegistry(config).add(root)
    with Store(db_path(config / project.id)):
        pass

    def busy(_store: Store) -> int:
        raise sqlite3.OperationalError("database is locked")

    with TestClient(
        create_hub_app(config, watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        monkeypatch.setattr(Store, "count_files", busy)
        response = client.get("/api/projects")
        assert response.status_code == 503
        assert response.json() == {"detail": "busy, retrying"}


def test_watchdog_logs_event_loop_stall(tmp_path: Path) -> None:
    app = create_hub_app(tmp_path / "config", watch=False)

    @app.get("/test-stall")
    async def stall() -> dict[str, bool]:
        time.sleep(1.5)
        return {"ok": True}

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/test-stall").json() == {"ok": True}
    log = (tmp_path / "config" / "hub.log").read_text(encoding="utf-8")
    assert "event loop stalled >1s" in log
    assert "stall" in log


def test_cancel_and_shutdown_do_not_wait_for_ui_worker_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from anyio import to_thread

    root = tmp_path / "root"
    root.mkdir()
    config = tmp_path / "config"
    project = ProjectRegistry(config).add(root)
    stopped: list[bool] = []
    app = create_hub_app(
        config,
        watch=False,
        instance_token="test-token",
        request_shutdown=lambda: stopped.append(True),
    )
    entered, release = threading.Event(), threading.Event()

    @app.get("/test-limit-workers")
    async def limit_workers() -> dict[str, bool]:
        to_thread.current_default_thread_limiter().total_tokens = 1
        return {"ok": True}

    @app.get("/test-block-worker")
    def block_worker() -> dict[str, bool]:
        entered.set()
        release.wait(10)
        return {"ok": True}

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/test-limit-workers").status_code == 200
        monkeypatch.setattr(TestService, "cancel", lambda _service: True)
        worker = threading.Thread(target=lambda: client.get("/test-block-worker"))
        worker.start()
        try:
            assert entered.wait(3)
            started = time.monotonic()
            assert client.post(f"/p/{project.id}/api/tests/cancel").status_code == 202
            assert (
                client.post("/api/shutdown", headers={"X-Synapse-Token": "test-token"}).status_code
                == 200
            )
            assert time.monotonic() - started < 1
            assert stopped == [True]
        finally:
            release.set()
            worker.join(timeout=5)
