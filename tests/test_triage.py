"""Failure classification and evidence from run history."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store
from encomm_synapse.triage import environment_failure, triage_failures

FIXTURES = Path(__file__).parent / "fixtures"
TEST = "tests/test_calc.py::test_total"
NODE = "calc/core.py::add_all"


def _setup(tmp_path: Path) -> tuple[Path, Path]:
    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(FIXTURES / "py_failing", root)
    Indexer(root, state).index()
    return root, state


def _result(state: Path, status: str, run_id: str, detail: dict[str, object] | None = None) -> None:
    with Store(db_path(state)) as store:
        store.append_event("test.run.started", {"run_id": run_id})
        store.set_test_statuses(
            [(TEST, status, run_id, "now", json.dumps(detail) if detail else None)]
        )
        store.append_event("test.run.finished", {"run_id": run_id})


@pytest.mark.parametrize(
    "text",
    [
        "Connection refused",
        "PermissionError: permission denied",
        "MemoryError: out of memory",
        "test run timed out after 20s",
        "tool not found",
        "ModuleNotFoundError: No module named 'thirdparty'",
        "ImportError: cannot import name 'foo' from 'thirdparty'",
        "java.lang.ClassNotFoundException: external.Missing",
        'cannot find package "external.example/lib"',
        "ld: cannot find -lmissing",
    ],
)
def test_environment_patterns(text: str, tmp_path: Path) -> None:
    assert environment_failure(text, {"calc/core.py"}, {"checked"}, tmp_path)


def test_local_module_and_file_are_not_environment(tmp_path: Path) -> None:
    files = {"calc/core.py", "missing.py"}
    assert not environment_failure(
        "ModuleNotFoundError: No module named 'calc'", files, set(), tmp_path
    )
    assert not environment_failure(
        f"FileNotFoundError: '{tmp_path / 'missing.py'}'", files, set(), tmp_path
    )
    assert environment_failure(
        f"FileNotFoundError: '{tmp_path.parent / 'outside'}'", files, set(), tmp_path
    )
    (tmp_path / "go.mod").write_text("module example.com/local\n", encoding="utf-8")
    assert not environment_failure(
        'cannot find package "example.com/local/internal"', files, set(), tmp_path
    )


def test_new_preexisting_regression_and_culprit_filter(tmp_path: Path) -> None:
    _, state = _setup(tmp_path)
    detail: dict[str, object] = {
        "test_id": TEST,
        "status": "failed",
        "message": "bad",
        "frames": [],
        "failure_path": [TEST, NODE],
    }
    _result(state, "failed", "first", detail)
    assert triage_failures(state)[0]["triage"] == "new_test"
    _result(state, "failed", "second", detail)
    assert triage_failures(state)[0]["triage"] == "pre_existing"
    _result(state, "passed", "third")
    with Store(db_path(state)) as store:
        store.append_event(
            "node.changed",
            {
                "changes": [
                    {"id": NODE, "path": "calc/core.py", "change": "modified"},
                    {"id": "unrelated.py::other", "path": "unrelated.py", "change": "modified"},
                ]
            },
        )
    _result(state, "failed", "fourth", detail)
    failure = triage_failures(state)[0]
    assert failure["triage"] == "regression"
    assert failure["introduced_in"] == "fourth"
    assert [change["id"] for change in failure["culprit_changes"]] == [NODE]


def test_test_suspect_and_flips(tmp_path: Path) -> None:
    _, state = _setup(tmp_path)
    detail: dict[str, object] = {
        "test_id": TEST,
        "status": "failed",
        "message": "bad",
        "frames": [{"path": "tests/test_calc.py", "line": 5}],
        "failure_path": [TEST],
    }
    _result(state, "passed", "first")
    with Store(db_path(state)) as store:
        store.append_event(
            "node.changed",
            {"changes": [{"id": TEST, "path": "tests/test_calc.py", "change": "modified"}]},
        )
    _result(state, "failed", "second", detail)
    assert triage_failures(state)[0]["test_suspect"] is True
    _result(state, "passed", "third")
    _result(state, "failed", "fourth", detail)
    failure = triage_failures(state)[0]
    assert failure["triage"] == "flaky"
    assert [row["status"] for row in failure["flip_history"]] == [
        "passed",
        "failed",
        "passed",
        "failed",
    ]


def test_fail_once_then_pass_is_flaky(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "conftest.py").write_text("", encoding="utf-8")
    (root / "tests" / "test_flaky.py").write_text(
        "import os\nfrom pathlib import Path\n\ndef test_flip():\n"
        "    flag = Path(os.environ['SYNAPSE_FLAKY_FLAG'])\n"
        "    if not flag.exists():\n        flag.write_text('seen')\n        assert False\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SYNAPSE_FLAKY_FLAG", str(tmp_path / "flag"))
    Indexer(root, state).index()
    summary = TestRunner(root, state).run()
    assert summary.totals["failed"] == 1
    failure = triage_failures(state, root)[0]
    assert failure["triage"] == "flaky"
    assert [row["status"] for row in failure["flip_history"]] == ["failed", "passed"]
    with TestClient(create_app(root, state)) as client:
        assert client.get("/api/tests/status").json()["failing"] == 0
        assert client.get("/api/tests/failures").json()[0]["triage"] == "flaky"


def test_rerun_disabled_and_run_timeout_is_environment(tmp_path: Path) -> None:
    root, state = _setup(tmp_path)
    save_config(state, TestConfig(rerun_failed=0))
    TestRunner(root, state).run()
    with Store(db_path(state)) as store:
        assert not any(row["rerun"] for row in store.test_history())
        store.append_event(
            "test.run.finished", {"run_id": "timeout", "error": "test run timed out after 1s"}
        )
    failure = triage_failures(state, root)[-1]
    assert failure["test_id"] == "[test run]"
    assert failure["triage"] == "environment"


def test_restored_current_status_does_not_use_later_history(tmp_path: Path) -> None:
    _, state = _setup(tmp_path)
    detail: dict[str, object] = {"test_id": TEST, "status": "failed", "message": "bad"}
    _result(state, "failed", "original", detail)
    with Store(db_path(state)) as store:
        statuses, coverage = store.benchmark_snapshot()
    _result(state, "passed", "temporary")
    with Store(db_path(state)) as store:
        store.restore_benchmark_snapshot(statuses, coverage)
    failure = triage_failures(state)[0]
    assert failure["triage"] == "new_test"
    assert [row["run_id"] for row in failure["flip_history"]] == ["original"]


def test_parameterized_failure_is_not_hidden_by_a_later_pass(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "conftest.py").write_text("", encoding="utf-8")
    (root / "tests" / "test_cases.py").write_text(
        "import pytest\n\n@pytest.mark.parametrize('value', [0, 1])\n"
        "def test_case(value):\n    assert value == 1\n",
        encoding="utf-8",
    )
    Indexer(root, state).index()
    save_config(state, TestConfig(rerun_failed=0))
    summary = TestRunner(root, state).run()
    assert (summary.totals["failed"], summary.totals["passed"]) == (1, 1)
    failure = triage_failures(state, root)[0]
    assert failure["test_id"] == "tests/test_cases.py::test_case"
    assert failure["triage"] == "new_test"
    with Store(db_path(state)) as store:
        events = store.events_since(0)
    assert all("text" not in event.payload for event in events if event.type == "test.result")
