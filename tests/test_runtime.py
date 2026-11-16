"""Runtime log following, grouping, mapping, and execution."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from encomm_synapse import check, cli
from encomm_synapse.diagnosis.context import build_context
from encomm_synapse.diagnosis.verify import verify_patch
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.live.runtime import LogFollower, TraceCollector, errors, record
from encomm_synapse.mcp_server import create_mcp_server
from encomm_synapse.paths import db_path
from encomm_synapse.problems import problems
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


def test_follower_start_truncate_and_rotate(tmp_path: Path) -> None:
    path = tmp_path / "application.log"
    path.write_text("old\n", encoding="utf-8")
    follower = LogFollower(path)
    assert follower.poll() == []
    with path.open("a", encoding="utf-8") as stream:
        stream.write("first\npart")
    assert follower.poll() == ["first"]
    with path.open("a", encoding="utf-8") as stream:
        stream.write("ial\n")
    assert follower.poll() == ["partial"]
    path.write_text("new\n", encoding="utf-8")
    assert follower.poll() == ["new"]
    path.write_text("rewritten and longer\n", encoding="utf-8")
    assert follower.poll() == ["rewritten and longer"]
    path.rename(tmp_path / "application.log.1")
    path.write_text("rotated\n", encoding="utf-8")
    assert follower.poll() == ["rotated"]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (
            'Traceback (most recent call last):\n  File "src.py", line 2, in f\n'
            "    fail()\nValueError: bad\n",
            "ValueError",
        ),
        ("TypeError: bad\n    at f (src.js:2:3)\n", "TypeError"),
        (
            'Exception in thread "main" java.lang.IllegalStateException: bad\n'
            "    at pkg.X.f(X.java:2)\n",
            "java.lang.IllegalStateException",
        ),
        ("panic: bad\n\ngoroutine 1 [running]:\nmain.f()\n\tsrc.go:2 +0x4\n", "panic"),
        ("thread 'main' panicked at src.rs:2: bad\n", "panic"),
        (
            "Unhandled exception. System.InvalidOperationException: bad\n"
            "   at X.F() in src.cs:line 2\n",
            "System.InvalidOperationException",
        ),
    ],
)
def test_trace_detection_by_language(text: str, kind: str) -> None:
    blocks: list[dict[str, Any]] = []
    collector = TraceCollector(blocks.append)
    collector.line("prior context")
    for line in text.splitlines():
        collector.line(line)
    collector.line("after context")
    collector.flush(final=True)
    assert len(blocks) == 1
    assert blocks[0]["type"] == kind
    assert blocks[0]["before"] == ["prior context"]
    assert "after context" in blocks[0]["after"] or "after context" in blocks[0]["lines"]


def test_grouping_throttle_problem_culprit_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    code = root / "src.py"
    code.write_text("def broken():\n    return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    code.write_text("def broken():\n    return 2\n", encoding="utf-8")
    LiveIndexer(root, state).run_once()
    block = {
        "type": "ValueError",
        "message": "bad",
        "lines": [
            "Traceback (most recent call last):",
            f'  File "{code}", line 2, in broken',
            "ValueError: bad",
        ],
        "before": ["before"],
        "after": ["after"],
    }
    now = datetime.now(UTC)
    first = record(root, state, block, now=now)
    record(root, state, block, now=now + timedelta(seconds=30))
    record(root, state, block, now=now + timedelta(seconds=61))
    record(root, state, block, now=now + timedelta(seconds=62))
    moved = {**block, "lines": [item.replace("line 2", "line 1") for item in block["lines"]]}
    assert (
        record(root, state, moved, now=now + timedelta(seconds=63))["signature"]
        == first["signature"]
    )
    assert errors(state)[0]["occurrences"] == 5
    assert first["nodes"] == ["src.py::broken"]
    with Store(db_path(state)) as store:
        events = store.events_since(0)
    assert [event.type for event in events].count("runtime.error") == 1
    assert [event.type for event in events].count("runtime.error.repeat") == 1
    problem = next(item for item in problems(state, root) if item["kind"] == "runtime")
    assert problem["root_node"] == "src.py::broken"
    assert problem["culprit_change"]["id"] == "src.py::broken"
    assert problem["occurrences"] == 5
    context = build_context(root, state, 20000, problem["id"])
    assert "ValueError: bad" in context and "before" in context and "after" in context
    server: Any = create_mcp_server(root, state, enable_gate=True)
    result = asyncio.run(server.call_tool("synapse_runtime_errors", {}))
    assert result.structured_content["errors"][0]["occurrences"] == 5
    monkeypatch.setattr(check, "SETTLE_S", 0.01)
    monkeypatch.setattr(check, "POLL_S", 0.01)
    assert (
        check.check(root, state, since_seq=0, timeout=10)["runtime_errors"][0]["signature"]
        == first["signature"]
    )
    with TestClient(create_app(root, state)) as client:
        assert client.get("/api/runtime").json()[0]["occurrences"] == 5
        assert (
            client.put(
                "/api/runtime/config", json={"logs": [str(root / "a.log")], "command": []}
            ).status_code
            == 200
        )
        assert client.get("/api/runtime/config").json()["logs"] == [str(root / "a.log")]


def test_runtime_service_follows_new_lines(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    code = root / "src.py"
    code.write_text("def broken():\n    return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    log = tmp_path / "app.log"
    log.write_text("old\n", encoding="utf-8")
    state.joinpath("runtime.json").write_text(
        json.dumps({"logs": [str(log)], "command": []}), encoding="utf-8"
    )
    with TestClient(create_app(root, state)):
        time.sleep(0.4)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(
                f'Traceback (most recent call last):\n  File "{code}", line 2, in broken\n'
                "ValueError: bad\n"
            )
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not errors(state):
            time.sleep(0.1)
        assert errors(state)[0]["nodes"] == ["src.py::broken"]


def test_cli_run_captures_and_echoes_without_writing_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "src.py").write_text("def broken():\n    raise ValueError('bad')\n", encoding="utf-8")
    command = "import traceback,src\ntry: src.broken()\nexcept Exception: traceback.print_exc()"
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    exit_code = cli.main(
        ["run", "--state-dir", str(state), str(root), "--", sys.executable, "-c", command]
    )
    assert exit_code == 0
    assert "ValueError: bad" in capsys.readouterr().out
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    assert "ValueError: bad" in next((state / "runtime").glob("*.log")).read_text(encoding="utf-8")
    assert errors(state)[0]["nodes"] == ["src.py::broken"]


def test_runtime_patch_runs_reaching_tests_but_stays_unverified(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "conftest.py").write_text("", encoding="utf-8")
    (root / "src.py").write_text("def broken():\n    return 1\n", encoding="utf-8")
    (root / "tests" / "test_src.py").write_text(
        "from src import broken\ndef test_broken(): assert broken() > 0\n", encoding="utf-8"
    )
    Indexer(root, state).index()
    save_config(state, TestConfig(rerun_failed=0))
    assert TestRunner(root, state).run().totals["passed"] == 1
    patch = (
        "--- a/src.py\n+++ b/src.py\n@@ -1,2 +1,2 @@\n def broken():\n"
        "-    return 1\n+    return 2\n"
    )
    result = verify_patch(
        root, state, state / "diagnosis", "a", 0, patch, timeout=40, runtime_root="src.py::broken"
    )
    assert result["verdict"] == "unverified"
    assert result["tests"] == ["tests/test_src.py::test_broken"]


@pytest.mark.parametrize(
    ("name", "source", "trace"),
    [
        ("src.py", "def f():\n    return 1\n", 'File "src.py", line 2, in f'),
        ("src.js", "function f() {\n return 1;\n}\n", "    at f (src.js:2:3)"),
        (
            "pkg/X.java",
            "package pkg;\nclass X { int f() { return 1; } }\n",
            "    at pkg.X.f(X.java:2)",
        ),
        ("src.go", "package main\nfunc f() int { return 1 }\n", "\tsrc.go:2 +0x4"),
        ("src.rs", "pub fn f() -> i32 {\n 1\n}\n", "thread 'main' panicked at src.rs:2: bad"),
        ("src.cs", "class X {\n int F() { return 1; }\n}\n", "   at X.F() in src.cs:line 2"),
    ],
)
def test_runtime_frame_mapping_per_language(
    tmp_path: Path, name: str, source: str, trace: str
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(source, encoding="utf-8")
    Indexer(root, state).index()
    block = {"type": "Error", "message": "bad", "lines": [trace], "before": [], "after": []}
    result = record(root, state, block)
    assert result["frames"][0]["path"] == name
    assert result["frames"][0]["node_id"].startswith(name)


def test_runtime_capture_redacts_configured_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from encomm_synapse.live import runtime

    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "src.py").write_text(
        "def broken():\n    raise ValueError('secret-value')\n", encoding="utf-8"
    )
    monkeypatch.setattr(runtime, "secrets", lambda _config: ["secret-value"])
    command = "import traceback,src\ntry: src.broken()\nexcept Exception: traceback.print_exc()"
    assert (
        cli.main(["run", "--state-dir", str(state), str(root), "--", sys.executable, "-c", command])
        == 0
    )
    assert "secret-value" not in capsys.readouterr().out
    assert "secret-value" not in next((state / "runtime").glob("*.log")).read_text(encoding="utf-8")
    with Store(db_path(state)) as store:
        assert "secret-value" not in "".join(
            event.model_dump_json() for event in store.events_since(0)
        )
