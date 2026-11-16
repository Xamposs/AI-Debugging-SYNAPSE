"""Grouping and severity of current problems."""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.diagnosis.context import build_context
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.llm.config import LlmConfig, Provider, Roles
from encomm_synapse.llm.config import save_config as save_llm_config
from encomm_synapse.paths import db_path
from encomm_synapse.problems import problems
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def test_three_regressions_share_root_and_severity(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(FIXTURES / "py_failing", root)
    Indexer(root, state).index()
    tests = [
        "tests/test_calc.py::test_total",
        "tests/test_calc.py::test_average",
        "tests/test_calc.py::test_total_rejects_negative_values",
    ]
    with Store(db_path(state)) as store:
        store.append_event("test.run.started", {"run_id": "passed"})
        store.set_test_statuses([(item, "passed", "passed", "now", None) for item in tests])
        store.append_event("test.run.finished", {"run_id": "passed"})
        store.append_event(
            "node.changed",
            {
                "changes": [
                    {"id": "calc/core.py::add_all", "path": "calc/core.py", "change": "modified"}
                ]
            },
        )
        store.append_event("test.run.started", {"run_id": "failed"})
        store.set_test_statuses(
            [
                (
                    item,
                    "failed",
                    "failed",
                    "later",
                    json.dumps(
                        {
                            "test_id": item,
                            "status": "failed",
                            "frames": [{"path": "calc/core.py", "line": 8}],
                            "failure_path": [item, "calc/core.py::add_all"],
                        }
                    ),
                )
                for item in tests
            ]
        )
        store.append_event("test.run.finished", {"run_id": "failed"})
    result = problems(state, root)
    assert len(result) == 1
    assert result[0]["kind"] == "regression"
    assert result[0]["root_node"] == "calc/core.py::add_all"
    assert len(result[0]["tests"]) == 3
    assert result[0]["severity"] == 12
    assert result[0]["culprit_change"]["id"] == "calc/core.py::add_all"
    with TestClient(create_app(root, state)) as client:
        assert client.get("/api/problems").json() == result
    context = build_context(root, state, 60000, result[0]["id"])
    assert context.startswith("# Problems, triage, and culprit diffs")
    assert result[0]["id"] in context
    assert "regression" in context


def test_test_only_frames_group_by_shared_culprit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse import problems as problem_module

    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(FIXTURES / "py_failing", root)
    Indexer(root, state).index()
    change = {
        "id": "calc/core.py::add_all",
        "seq": 8,
        "on_path": False,
        "covered": True,
        "distance": 2,
    }
    failures = [
        {
            "test_id": f"tests/test_calc.py::{name}",
            "triage": "regression",
            "frames": [{"path": "tests/test_calc.py", "line": line}],
            "culprit_changes": [change],
        }
        for name, line in (("test_total", 5), ("test_average", 9))
    ]
    monkeypatch.setattr(problem_module, "triage_failures", lambda *_args: failures)
    grouped = problems(state, root)
    assert len(grouped) == 1
    assert {item["test_id"] for item in grouped[0]["tests"]} == {
        "tests/test_calc.py::test_total",
        "tests/test_calc.py::test_average",
    }
    assert grouped[0]["root_node"] == "calc/core.py::add_all"
    assert grouped[0]["culprit_change"]["seq"] == 8


def test_run_publishes_current_problems(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(FIXTURES / "py_failing", root)
    Indexer(root, state).index()
    save_config(state, TestConfig(rerun_failed=0))
    summary = TestRunner(root, state).run()
    with Store(db_path(state)) as store:
        event = store.latest_event("problems.updated")
    assert event is not None
    assert event.payload["run_id"] == summary.run_id
    assert event.payload["problems"] == problems(state, root)


def test_diagnose_api_accepts_a_problem_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    app = create_app(root, state)
    calls: list[str | None] = []

    def start(*, problem_id: str | None = None) -> str:
        calls.append(problem_id)
        return "0123456789abcdef"

    monkeypatch.setattr(app.state.diagnosis_service, "start", start)
    with TestClient(app) as client:
        response = client.post("/api/diagnose", json={"problem_id": "selected"})
    assert response.status_code == 202
    assert calls == ["selected"]


def test_diagnose_api_reports_and_passes_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state, config = tmp_path / "repo", tmp_path / "state", tmp_path / "config"
    root.mkdir()
    save_llm_config(
        LlmConfig(
            providers={"a": Provider(kind="openai", base_url="http://127.0.0.1:1", model="fake")},
            roles=Roles(a="a"),
        ),
        config,
    )
    app = create_app(root, state, config_dir=config)
    with TestClient(app) as client:
        assert client.post("/api/diagnose", json={"mode": "panel"}).status_code == 400
    seen: list[str | None] = []

    def start(*, problem_id: str | None = None, mode: str | None = None) -> str:
        seen.append(mode)
        return "0123456789abcdef"

    monkeypatch.setattr(app.state.diagnosis_service, "start", start)
    with TestClient(app) as client:
        modes = client.get("/api/diagnoses/modes").json()
        assert modes["default"] == "single"
        assert modes["modes"]["single"]["max_calls"] == 6
        assert "role b" in modes["modes"]["pair"]["reason"]
        assert client.post("/api/diagnose", json={"mode": "single"}).status_code == 202
    assert seen == ["single"]


def test_auto_diagnosis_queues_only_eligible_problems_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse import problems as problem_module
    from encomm_synapse.server import diagnosis as diagnosis_server

    root, state, config = tmp_path / "repo", tmp_path / "state", tmp_path / "config"
    root.mkdir()
    save_llm_config(
        LlmConfig(
            providers={"a": Provider(kind="openai", base_url="http://127.0.0.1:1", model="fake")},
            roles=Roles(a="a"),
            auto_diagnose=True,
        ),
        config,
    )
    entries = [
        {"id": kind, "kind": kind, "tests": [{"test_id": kind}]}
        for kind in ("environment", "pre_existing", "regression", "new_test")
    ]
    monkeypatch.setattr(problem_module, "problems", lambda *_args: entries)
    calls: list[str] = []
    completed = threading.Event()

    def fake_diagnose(*_args: object, **kwargs: object) -> dict[str, object]:
        problem_id = str(kwargs["problem_id"])
        calls.append(problem_id)
        directory = state / "diagnosis" / str(kwargs["diagnosis_id"])
        directory.mkdir(parents=True)
        (directory / "result.json").write_text(
            json.dumps({"problem_id": problem_id}), encoding="utf-8"
        )
        if len(calls) == 2:
            completed.set()
        return {}

    monkeypatch.setattr(diagnosis_server, "diagnose", fake_diagnose)
    service = diagnosis_server.DiagnosisService(root, state, config)
    service.auto_after_tests()
    assert completed.wait(10)
    deadline = time.monotonic() + 5
    while (
        service._thread is not None and service._thread.is_alive() and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    service.auto_after_tests()
    assert calls == ["regression", "new_test"]
