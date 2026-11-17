"""Test choices, streamed pytest progress and cancellation."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


def _project(tmp_path: Path) -> tuple[Path, Path]:
    root, state = tmp_path / "project", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="\n")
    (root / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8", newline="\n")
    (root / "tests" / "test_app.py").write_text(
        "import time\nfrom app import f\n\n"
        "def test_fast():\n    assert f() == 1\n\n"
        "def test_slow():\n    time.sleep(60)\n",
        encoding="utf-8",
        newline="\n",
    )
    Indexer(root, state).index()
    save_config(state, TestConfig(rerun_failed=0, auto_run=False))
    return root, state


def test_run_menu_selects_affected_failed_full_and_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = _project(tmp_path)
    test_id = "tests/test_app.py::test_fast"
    with Store(db_path(state)) as store:
        store.replace_coverage({test_id: ["app.py::f"]})
        store.set_test_statuses([(test_id, "failed", "old", "now", None)])
        store.append_event("node.changed", {"changes": [{"id": "app.py::f"}]})
    app = create_app(root, state)
    calls: list[tuple[str, list[str] | None]] = []

    def start(trigger: str, selection: list[str] | None = None) -> str:
        calls.append((trigger, selection))
        return "test-run"

    monkeypatch.setattr(app.state.test_service, "start", start)
    with TestClient(app) as client:
        page = client.get("/").text
        for choice in ("affected", "failed", "full", "map"):
            assert f'data-run="{choice}"' in page
            assert client.post("/api/tests/run", params={"trigger": choice}).status_code == 202
        assert client.post("/api/tests/cancel").status_code == 409
    assert calls == [
        ("affected", [test_id]),
        ("failed", [test_id]),
        ("full", None),
        ("map", None),
    ]


@pytest.mark.parametrize("mixed", [False, True])
def test_streaming_progress_and_cancel_keep_completed_results(tmp_path: Path, mixed: bool) -> None:
    root, state = _project(tmp_path)
    if mixed:
        (root / "Cargo.toml").write_text("[package]\nname='example'\n", encoding="utf-8")
    app = create_app(root, state)
    app.state.check_service.stop()
    with TestClient(app) as client:
        assert client.post("/api/tests/run?trigger=full").status_code == 202
        deadline = time.monotonic() + 30
        progress = None
        while time.monotonic() < deadline:
            status = client.get("/api/tests/status").json()
            progress = status.get("progress")
            if progress and progress["done"] >= 1 and "test_slow" in (progress["current"] or ""):
                break
            time.sleep(0.1)
        assert progress is not None and progress["done"] == 1 and progress["total"] == 2
        assert client.post("/api/tests/cancel").status_code == 202
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status = client.get("/api/tests/status").json()
            if not status["running"]:
                break
            time.sleep(0.1)
        assert not status["running"]
        assert status["last_run"]["cancelled"] is True
        assert status["last_run"]["totals"]["tests"] == 1
    with Store(db_path(state)) as store:
        assert store.test_statuses()["tests/test_app.py::test_fast"] == "passed"
        assert any(event.type == "test.progress" for event in store.events_since(0))
    assert not (root / ".pytest_cache").exists()
    assert any(path.is_dir() for path in state.glob("t-*"))


def test_list_tests_filters_status_and_search(tmp_path: Path) -> None:
    root, state = _project(tmp_path)
    with Store(db_path(state)) as store:
        store.set_test_statuses(
            [
                ("tests/test_app.py::test_fast", "passed", "abc123", "today", None),
                ("tests/test_app.py::test_slow", "error", "abc123", "today", None),
            ]
        )
    with TestClient(create_app(root, state)) as client:
        assert len(client.get("/api/tests/list").json()) == 2
        failed = client.get("/api/tests/list", params={"status": "failed", "q": "SLOW"}).json()
        assert len(failed) == 1
        assert failed[0]["status"] == "error"
        assert failed[0]["duration_s"] is None
        assert client.get("/api/tests/list", params={"status": "other"}).status_code == 400


def test_ingested_test_duration_is_available_without_junit_file(tmp_path: Path) -> None:
    from encomm_synapse.runner.junit import CaseResult
    from encomm_synapse.runner.run import _ingest

    root, state = _project(tmp_path)
    case = CaseResult("tests.test_app", "test_fast", "passed", None, "", 1.25)
    _ingest(root, state, state / "missing-trace", [case], "abc123", {})
    with TestClient(create_app(root, state)) as client:
        result = client.get("/api/tests/list").json()
    assert len(result) == 1
    assert result[0]["duration_s"] == 1.25
