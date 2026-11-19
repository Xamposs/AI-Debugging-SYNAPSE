"""User runs have no time limit by default; a reached limit keeps the partial results."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import (
    DEFAULT_TIMEOUT_S,
    TestConfig,
    load_config,
    run_limit,
    save_config,
)
from encomm_synapse.runner.run import RunLock, TestRunner
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


def _project(tmp_path: Path, sleep_s: int = 60) -> tuple[Path, Path]:
    root, state = tmp_path / "project", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="\n")
    (root / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8", newline="\n")
    (root / "tests" / "test_app.py").write_text(
        "import time\nfrom app import f\n\n"
        "def test_fast():\n    assert f() == 1\n\n"
        "def test_broken():\n    assert f() == 2\n\n"
        f"def test_slow():\n    time.sleep({sleep_s})\n",
        encoding="utf-8",
        newline="\n",
    )
    Indexer(root, state).index()
    return root, state


@pytest.mark.parametrize("trigger", ["manual", "full", "map", "affected", "failed"])
def test_user_runs_have_no_limit_by_default(trigger: str) -> None:
    assert run_limit(TestConfig(), trigger) is None


@pytest.mark.parametrize("trigger", ["auto", "agent", "check", "diagnosis", "isolate"])
def test_automatic_runs_keep_a_limit(trigger: str) -> None:
    assert run_limit(TestConfig(), trigger) == DEFAULT_TIMEOUT_S
    assert run_limit(TestConfig(timeout_s=5, manual_limit_s=60), trigger) == 5


def test_manual_limit_round_trips_and_legacy_files_mean_never(tmp_path: Path) -> None:
    (tmp_path / "tests.json").write_text(
        json.dumps({"auto_run": True, "timeout_s": 1200.0}), encoding="utf-8"
    )
    legacy = load_config(tmp_path)
    assert legacy.manual_limit_s is None
    assert run_limit(legacy, "full") is None
    save_config(tmp_path, TestConfig(manual_limit_s=1800.0))
    assert load_config(tmp_path).manual_limit_s == 1800.0
    save_config(tmp_path, TestConfig(manual_limit_s=None))
    assert load_config(tmp_path).manual_limit_s is None


def test_time_limit_keeps_completed_results(tmp_path: Path) -> None:
    root, state = _project(tmp_path)
    save_config(state, TestConfig(rerun_failed=0, auto_run=False, manual_limit_s=8))
    summary = TestRunner(root, state).run(trigger="full")
    assert summary.error is not None and "time limit" in summary.error
    assert summary.totals["tests"] == 2
    assert summary.totals["failed"] + summary.totals["errors"] == 1
    with Store(db_path(state)) as store:
        statuses = store.test_statuses()
        finished = store.latest_event("test.run.finished")
    assert statuses["tests/test_app.py::test_fast"] == "passed"
    assert statuses["tests/test_app.py::test_broken"] in {"failed", "error"}
    assert finished is not None
    assert finished.payload["stopped"] == "time_limit"
    assert finished.payload["limit_s"] == 8
    assert finished.payload["cancelled"] is False


def test_finished_payload_has_no_stop_for_a_normal_run(tmp_path: Path) -> None:
    root, state = _project(tmp_path, sleep_s=0)
    save_config(state, TestConfig(rerun_failed=0, auto_run=False))
    summary = TestRunner(root, state).run(trigger="full")
    assert summary.totals["tests"] == 3
    with Store(db_path(state)) as store:
        finished = store.latest_event("test.run.finished")
    assert finished is not None
    assert finished.payload["stopped"] is None
    assert finished.payload["limit_s"] is None


def test_run_lock_heartbeat_keeps_a_long_run_fresh(tmp_path: Path) -> None:
    lock = RunLock(tmp_path, "run", timeout_s=1)
    lock.acquire()
    try:
        old = time.time() - 3600
        import os

        os.utime(lock.path, (old, old))
        lock.touch()
        assert time.time() - lock.path.stat().st_mtime < 5
    finally:
        lock.release()


def test_config_api_sets_and_clears_the_limit(tmp_path: Path) -> None:
    root, state = _project(tmp_path, sleep_s=0)
    save_config(state, TestConfig(rerun_failed=0, auto_run=False))
    with TestClient(create_app(root, state)) as client:
        status = client.get("/api/tests/status").json()
        assert status["manual_limit_s"] is None
        assert 'id="run-limit"' in client.get("/").text
        status = client.put("/api/tests/config", json={"manual_limit_s": 1800}).json()
        assert status["manual_limit_s"] == 1800
        status = client.put("/api/tests/config", json={"auto_run": True}).json()
        assert status["manual_limit_s"] == 1800
        status = client.put("/api/tests/config", json={"manual_limit_s": None}).json()
        assert status["manual_limit_s"] is None
        assert client.put("/api/tests/config", json={"manual_limit_s": -1}).status_code == 422


def test_a_run_stopped_by_its_time_limit_is_not_an_environment_problem(tmp_path: Path) -> None:
    from encomm_synapse.triage import triage_failures

    root, state = _project(tmp_path, sleep_s=0)
    with Store(db_path(state)) as store:
        store.append_event(
            "test.run.finished",
            {
                "run_id": "limit",
                "error": "stopped after 20 min (time limit)",
                "stopped": "time_limit",
                "cancelled": False,
                "totals": {"tests": 1412, "passed": 1412, "failed": 0, "errors": 0, "skipped": 0},
            },
        )
    assert all(item["test_id"] != "[test run]" for item in triage_failures(state, root))
