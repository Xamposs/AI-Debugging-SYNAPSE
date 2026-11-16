"""Isolation minimizes edits only when replay provides consistent proof."""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.diagnosis.context import build_context
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.isolate import Outcome, _signature, apply_hunks, ddmin, hunks_for, isolate
from encomm_synapse.live import LiveIndexer
from encomm_synapse.mcp_server import create_mcp_server
from encomm_synapse.paths import db_path
from encomm_synapse.problems import problems
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


def test_three_changes_isolate_one_hunk() -> None:
    outcomes = ddmin(3, lambda subset: "fail" if 1 in subset else "pass")
    assert outcomes["proven"] is True
    assert outcomes["indices"] == [1]
    assert outcomes["runs"] <= 16


def test_interacting_hunks_and_flaky_results() -> None:
    outcomes = ddmin(3, lambda subset: "fail" if {0, 2} <= subset else "pass")
    assert outcomes["proven"] is True
    assert outcomes["indices"] == [0, 2]
    count = 0

    def flaky(subset: set[int]) -> Outcome:
        nonlocal count
        count += 1
        return "fail" if count == 1 else "pass"

    assert ddmin(3, flaky)["proven"] is False


def test_unresolved_and_budget_cannot_prove() -> None:
    def run(subset: set[int]) -> Outcome:
        return "fail" if len(subset) == 20 else "unresolved"

    result = ddmin(20, run, 7)
    assert result["proven"] is False
    assert result["runs"] <= 7
    assert result["unresolved"]


def test_hunk_replay_respects_separated_file_regions() -> None:
    before = "".join(f"line {i}\n" for i in range(30))
    after = before.replace("line 2\n", "line 2 changed\n").replace("line 23\n", "line 23 changed\n")
    hunks = hunks_for("example.py", before, after)
    assert len(hunks) == 2
    result = apply_hunks({"example.py": before}, hunks, {1})
    assert result["example.py"] == before.replace("line 23\n", "line 23 changed\n")
    assert apply_hunks({"example.py": before}, hunks, {0, 1})["example.py"] == after


def test_replays_snapshot_hunks_in_work_copy(tmp_path: Path) -> None:
    root, state = tmp_path / "project", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    core = root / "core.py"
    baseline = (
        "def checked(value):\n    return value\n"
        + "\n" * 8
        + "def total(values):\n    return sum(checked(v) for v in values)\n"
        + "\n" * 8
        + "def unrelated():\n    return 10\n"
    )
    core.write_text(baseline, encoding="utf-8")
    (root / "tests" / "test_total.py").write_text(
        "from core import total\n\ndef test_total():\n    assert total([1, 2, 3]) == 6\n",
        encoding="utf-8",
    )
    Indexer(root, state).index()
    save_config(state, TestConfig(timeout_s=120, rerun_failed=0))
    test_id = "tests/test_total.py::test_total"
    assert TestRunner(root, state).run(selection=[test_id]).totals["passed"] == 1
    changed = (
        baseline.replace("return value\n", "return value + 0\n")
        .replace(
            "return sum(checked(v) for v in values)", "return sum(checked(v) for v in values) + 1"
        )
        .replace("return 10\n", "return 20\n")
    )
    core.write_text(changed, encoding="utf-8")
    LiveIndexer(root, state).run_once()
    assert TestRunner(root, state).run(selection=[test_id]).totals["failed"] == 1
    issue = next(item for item in problems(state, root) if item["kind"] == "regression")
    result = isolate(root, state, issue["id"])
    assert result["proven"] is True
    assert len(result["hunks"]) == 1
    assert "+    return sum(checked(v) for v in values) + 1" in result["diff"]
    assert "return 20" not in result["diff"]
    assert core.read_text(encoding="utf-8") == changed
    updated = next(item for item in problems(state, root) if item["id"] == issue["id"])
    assert updated["proven_culprit"]["diff"] == result["diff"]
    context = build_context(root, state, 60000, problem_id=issue["id"])
    assert context.startswith("# Proven culprit")
    assert result["diff"] in context
    config_dir = tmp_path / "other-user-config"
    config_dir.mkdir()
    (config_dir / "llm.json").write_text(
        json.dumps(
            {
                "providers": {
                    "local": {
                        "kind": "openai",
                        "base_url": "http://127.0.0.1:1234",
                        "model": "local",
                        "api_key": "return value",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="snapshots contain configured credentials"):
        isolate(root, state, issue["id"], config_dir=config_dir)
    (config_dir / "llm.json").write_text(
        json.dumps(
            {
                "providers": {
                    "local": {
                        "kind": "openai",
                        "base_url": "http://127.0.0.1:1234",
                        "model": "local",
                        "api_key": "core.py",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    protected = isolate(root, state, issue["id"], config_dir=config_dir)
    assert protected["proven"]
    assert protected["hunks"][0]["path"] == "[REDACTED]"
    assert "core.py" not in protected["diff"]
    assert TestRunner(root, state).run(selection=[test_id]).totals["failed"] == 1
    repeated = next(item for item in problems(state, root) if item["id"] == issue["id"])
    assert repeated["proven_culprit"]["proven"] is True
    with Store(db_path(state)) as store:
        store.append_event(
            "culprit.isolated",
            {
                "problem_id": issue["id"],
                "introduced_in": issue["tests"][0]["introduced_in"],
                "proven": False,
            },
        )
    updated = next(item for item in problems(state, root) if item["id"] == issue["id"])
    assert "proven_culprit" not in updated


def test_two_interacting_changes_require_both(tmp_path: Path) -> None:
    root, state = tmp_path / "project", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    core = root / "core.py"
    baseline = (
        "def a():\n    return False  # a\n"
        + "\n" * 8
        + "def b():\n    return False  # b\n"
        + "\n" * 8
        + "def other():\n    return 1\n"
        + "\n" * 8
        + "def total():\n    return 7 if a() and b() else 6\n"
    )
    core.write_text(baseline, encoding="utf-8")
    (root / "tests" / "test_total.py").write_text(
        "from core import total\n\ndef test_total():\n    assert total() == 6\n", encoding="utf-8"
    )
    Indexer(root, state).index()
    save_config(state, TestConfig(timeout_s=120, rerun_failed=0))
    test_id = "tests/test_total.py::test_total"
    assert TestRunner(root, state).run(selection=[test_id]).totals["passed"] == 1
    changed = (
        baseline.replace("False  # a", "True  # a")
        .replace("False  # b", "True  # b")
        .replace("return 1", "return 2")
    )
    core.write_text(changed, encoding="utf-8")
    LiveIndexer(root, state).run_once()
    assert TestRunner(root, state).run(selection=[test_id]).totals["failed"] == 1
    issue = next(item for item in problems(state, root) if item["kind"] == "regression")
    result = isolate(root, state, issue["id"])
    assert result["proven"] is True
    assert len(result["hunks"]) == 2
    assert "+    return True  # a" in result["diff"]
    assert "+    return True  # b" in result["diff"]
    assert "+    return 2" not in result["diff"]
    assert core.read_text(encoding="utf-8") == changed


def test_file_creation_and_deletion_replay() -> None:
    add = hunks_for("added.py", None, "value = 1\n")
    delete = hunks_for("deleted.py", "value = 2\n", None)
    hunks = add + delete
    base = {"added.py": None, "deleted.py": "value = 2\n"}
    assert apply_hunks(base, hunks, set()) == base
    assert apply_hunks(base, hunks, {0}) == {"added.py": "value = 1\n", "deleted.py": "value = 2\n"}
    assert apply_hunks(base, hunks, {1}) == {"added.py": None, "deleted.py": None}
    assert hunks_for("unchanged.py", None, None) == []


def test_isolation_setting_and_mcp_exposure(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    Indexer(root, state).index()
    with TestClient(
        create_app(root, state, allowed_hosts=["127.0.0.1"]), base_url="http://127.0.0.1:8765"
    ) as client:
        assert client.get("/api/isolation/config").json() == {"auto_isolate": True, "max_runs": 16}
        response = client.put("/api/isolation/config", json={"auto_isolate": False, "max_runs": 5})
        assert response.json() == {"auto_isolate": False, "max_runs": 5}
        assert client.put("/api/isolation/config", json={"max_runs": 17}).status_code == 422
        assert client.post("/api/problems/no-such-problem/isolate").status_code == 404
        assert (
            client.post(
                "/api/problems/no-such-problem/isolate", headers={"origin": "http://evil.example"}
            ).status_code
            == 403
        )
    server = create_mcp_server(root, state, enable_gate=True)
    assert "synapse_isolate" in {tool.name for tool in asyncio.run(server.list_tools())}


def test_failure_signature_ignores_exception_names_in_source_lines() -> None:
    assert _signature(
        "assert 3 == 4", "    raise ValueError('not reached')\nE   assert 3 == 4"
    ) == ("assertion", "assert 3 == 4")
    assert _signature("ValueError: wrong", "E   ValueError: wrong") == ("exception", "ValueError")
    assert _signature("TypeError: wrong", "E   TypeError: wrong") != _signature(
        "ValueError: wrong", "E   ValueError: wrong"
    )
