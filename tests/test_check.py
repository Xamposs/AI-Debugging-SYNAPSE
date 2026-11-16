"""CLI and MCP agent checks over real affected pytest runs."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from encomm_synapse import cli
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.mcp_server import create_mcp_server
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.store import Store


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.setattr("encomm_synapse.check.SETTLE_S", 0.05)
    monkeypatch.setattr("encomm_synapse.check.POLL_S", 0.02)
    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "conftest.py").write_text("", encoding="utf-8")
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(
        "import os\nimport time\nfrom calc import add\n\n"
        "def test_add():\n"
        "    if os.getenv('SYNAPSE_TEST_SLOW'):\n        time.sleep(10)\n"
        "    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    Indexer(root, state).index()
    save_config(state, TestConfig(rerun_failed=0))
    assert TestRunner(root, state).run().totals["passed"] == 1
    return root, state


def test_cli_check_broken_clean_and_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, state = _project(tmp_path, monkeypatch)
    path = root / "calc.py"
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("a + b", "a - b"), encoding="utf-8")
    args = ["check", str(root), "--state-dir", str(state), "--json", "--timeout", "30"]
    assert cli.main(args) == 1
    broken = json.loads(capsys.readouterr().out)
    assert broken["verdict"] == "broken"
    change = broken["problems"][0]["culprit_change"]
    assert change["id"] == "calc.py::add"
    assert "-    return a + b" in change["diff"]
    assert "+    return a - b" in change["diff"]
    path.write_text(original, encoding="utf-8")
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "clean"
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "no tests selected"


def test_check_timeout_stops_the_run_without_advancing_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, state = _project(tmp_path, monkeypatch)
    path = root / "calc.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace("a + b", "a + b + 0"), encoding="utf-8"
    )
    monkeypatch.setenv("SYNAPSE_TEST_SLOW", "1")
    started = time.monotonic()
    assert (
        cli.main(["check", str(root), "--state-dir", str(state), "--json", "--timeout", "1"]) == 2
    )
    assert time.monotonic() - started < 8
    assert json.loads(capsys.readouterr().out)["verdict"] == "unknown"
    with Store(db_path(state)) as store:
        assert store.last_check_seq() == 0
    assert not (state / "tests.lock").exists()


def test_mcp_gate_is_available_to_cli_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = _project(tmp_path, monkeypatch)
    path = root / "calc.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace("a + b", "a + b + 0"), encoding="utf-8"
    )
    server: Any = create_mcp_server(root, state, enable_gate=True)
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert {"synapse_check", "synapse_problems"} <= names
    result = asyncio.run(server.call_tool("synapse_check", {"since_seq": 0}))
    assert result.structured_content["verdict"] == "clean"
    listed = asyncio.run(server.call_tool("synapse_problems", {}))
    assert listed.structured_content == {"problems": []}


def test_check_rejects_changes_during_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse import check as check_module

    root, state = _project(tmp_path, monkeypatch)
    path = root / "calc.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace("a + b", "a + b + 0"), encoding="utf-8"
    )

    def changed_during_run(*_args: object) -> dict[str, str]:
        path.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        return {"run_id": "not-a-real-run"}

    monkeypatch.setattr(check_module, "_run_worker", changed_during_run)
    result = check_module.check(root, state, timeout=10)
    assert result["verdict"] == "unknown"
    assert "changed" in result["reason"]
    with Store(db_path(state)) as store:
        assert store.last_check_seq() == 0


def test_check_rejects_a_failure_hidden_by_a_later_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse import check as check_module

    root, state = _project(tmp_path, monkeypatch)
    path = root / "calc.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace("a + b", "a + b + 0"), encoding="utf-8"
    )
    test_id = "tests/test_calc.py::test_add"

    def hidden_failure(*_args: object) -> dict[str, Any]:
        with Store(db_path(state)) as store:
            store.set_test_statuses([(test_id, "passed", "fake-run", "now", None)])
        return {"run_id": "fake-run", "failed_ids": [test_id], "totals": {"tests": 2}}

    monkeypatch.setattr(check_module, "_run_worker", hidden_failure)
    result = check_module.check(root, state, timeout=10)
    assert result["verdict"] == "unknown"
    assert "hidden" in result["reason"]
    with Store(db_path(state)) as store:
        assert store.last_check_seq() == 0


def test_cli_mcp_enables_gate_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from encomm_synapse import mcp_server

    root, state = _project(tmp_path, monkeypatch)
    seen: list[tuple[bool, str]] = []

    class FakeServer:
        def run(self, transport: str) -> None:
            seen.append((enabled[0], transport))

    enabled = [False]

    def create(_root: Path, _state: Path, *, enable_gate: bool = False) -> FakeServer:
        enabled[0] = enable_gate
        return FakeServer()

    monkeypatch.setattr(mcp_server, "create_mcp_server", create)
    assert cli.main(["mcp", str(root), "--state-dir", str(state)]) == 0
    assert seen == [(True, "stdio")]
