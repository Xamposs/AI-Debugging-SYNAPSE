"""Static checker formats, isolation, snapshots and problem integration."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse import check
from encomm_synapse.checks import runner
from encomm_synapse.checks.parsers import parse
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.problems import problems
from encomm_synapse.runner import adapters
from encomm_synapse.server.app import create_app

FAKE = Path(__file__).parent / "data" / "fake_checker.py"
SAMPLES = {
    "ruff": '[{"filename":"src.py","location":{"row":2,"column":3},"code":"E901","message":"bad"}]',
    "mypy": "src.py:2:3: error: bad  [E1]",
    "pyright": (
        '{"generalDiagnostics":[{"file":"src.py","range":{"start":{"line":1,'
        '"character":2}},"severity":"error","rule":"E1","message":"bad"}]}'
    ),
    "tsc": "src.py(2,3): error TS1234: bad",
    "eslint": (
        '[{"filePath":"src.py","messages":[{"line":2,"column":3,"severity":2,'
        '"ruleId":"E1","message":"bad"}]}]'
    ),
    "cargo-check": (
        '{"reason":"compiler-message","message":{"level":"error",'
        '"message":"bad","code":{"code":"E1"},"spans":[{"file_name":"src.py",'
        '"line_start":2,"column_start":3,"is_primary":true}]}}'
    ),
    "go-vet": "src.py:2:3: bad",
    "javac": "[ERROR] src.java:[2,3] bad",
    "dotnet-build": "src.py(2,3): error CS1234: bad [project.csproj]",
    "c-cpp": "src.py:2:3: error: bad",
}
MARKERS = {
    "ruff": "ruff.toml",
    "mypy": "mypy.ini",
    "pyright": "pyrightconfig.json",
    "tsc": "tsconfig.json",
    "eslint": "eslint.config.js",
    "cargo-check": "Cargo.toml",
    "go-vet": "go.mod",
    "javac": "pom.xml",
    "dotnet-build": "x.csproj",
    "c-cpp": "CMakeLists.txt",
}


def snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


@pytest.mark.parametrize("name", list(SAMPLES))
def test_tool_parser_and_read_only_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / MARKERS[name]).write_text("", encoding="utf-8")
    (root / "src.py").write_text("def function():\n    return 1\n", encoding="utf-8")
    (root / "src.java").write_text("class A { int x; }\n", encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("P5_TOOL_LOG", str(log))
    monkeypatch.setenv("P5_TOOL_OUTPUT", SAMPLES[name])
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    Indexer(root, state).index()
    before = snapshot(root)
    result = runner.run(root, state)
    assert snapshot(root) == before
    assert result["checkers"][name]["complete"]
    assert result["checkers"][name]["errors"] == 1
    assert len(runner.current(state)) == 1
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert Path(calls[-1]["env"]["TEMP"]).is_relative_to(state)
    assert Path(calls[-1]["env"]["XDG_CACHE_HOME"]).is_relative_to(state)
    if name in {"javac"}:
        assert Path(calls[-1]["cwd"]).is_relative_to(state)
    else:
        assert Path(calls[-1]["cwd"]) == root
    if name == "ruff":
        assert state / "ruff-cache" in [Path(arg) for arg in calls[-1]["args"]]
    if name == "mypy":
        assert state / "mypy-cache" in [Path(arg) for arg in calls[-1]["args"]]
    if name in {"tsc", "eslint"}:
        assert calls[-1]["env"]["npm_config_offline"] == "true"
    if name == "cargo-check":
        assert Path(calls[-1]["env"]["CARGO_TARGET_DIR"]) == state / "cargo-target"
        assert Path(calls[-1]["env"]["CARGO_HOME"]) == state / "cargo-home"
    if name == "go-vet":
        assert calls[-1]["env"]["GOPROXY"] == "off"
        assert Path(calls[-1]["env"]["GOMODCACHE"]) == state / "go-mod-cache"
    if name == "dotnet-build":
        assert state / "dotnet" in [Path(arg) for arg in calls[-1]["args"]]
    if name == "c-cpp":
        assert state / "cmake-build" in [Path(arg) for arg in calls[-1]["args"]]


@pytest.mark.parametrize("name", list(SAMPLES))
def test_parser_samples(name: str) -> None:
    item = parse(name, SAMPLES[name])[0]
    assert item["line"] == 2
    assert item["col"] == 3
    assert item["message"] == "bad"
    assert item["severity"] == "error"


def test_ruff_severity_defaults_and_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes = ["E901", "F821", "F822", "F823", "F631", "F701", "F829", "PLE1101", "E501", "F401"]
    payload = json.dumps(
        [
            {"filename": "src.py", "location": {"row": 1}, "code": code, "message": code}
            for code in codes
        ]
    )
    assert [row["severity"] for row in parse("ruff", payload)] == ["error"] * 8 + ["warning"] * 2
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    (root / "ruff.toml").write_text("", encoding="utf-8")
    (root / "src.py").write_text("x = 1\n", encoding="utf-8")
    (state / "checks.json").write_text(json.dumps({"ruff_error_codes": ["F401"]}), encoding="utf-8")
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "calls"))
    monkeypatch.setenv("P5_TOOL_OUTPUT", payload)
    result = runner.run(root, state)["checkers"]["ruff"]
    assert result["errors"] == 1
    assert result["warnings"] == 9


def test_diagnostic_identity_moves_and_static_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "ruff.toml").write_text("", encoding="utf-8")
    file = root / "src.py"
    file.write_text("def function():\n    return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("P5_TOOL_OUTPUT", "[]")
    monkeypatch.setenv("P5_TOOL_EXIT", "0")
    runner.run(root, state)
    file.write_text("def function():\n    return 2\n", encoding="utf-8")
    LiveIndexer(root, state).run_once()
    monkeypatch.setenv("P5_TOOL_OUTPUT", SAMPLES["ruff"])
    monkeypatch.setenv("P5_TOOL_EXIT", "1")
    first = runner.run(root, state)
    assert len(first["checkers"]["ruff"]["new"]) == 1
    problem = problems(state, root)[0]
    assert problem["kind"] == "static_error"
    assert problem["root_node"] == "src.py::function"
    assert problem["culprit_change"]["id"] == "src.py::function"
    moved = SAMPLES["ruff"].replace('"row":2', '"row":1')
    monkeypatch.setenv("P5_TOOL_OUTPUT", moved)
    again = runner.run(root, state)
    assert again["checkers"]["ruff"]["new"] == []
    assert again["checkers"]["ruff"]["fixed"] == []
    assert runner.current(state)[0]["first_seq"] == first["seq"]
    with TestClient(create_app(root, state)) as client:
        assert client.get("/api/diagnostics").json()[0]["message"] == "bad"
    monkeypatch.setattr(check, "SETTLE_S", 0.01)
    monkeypatch.setattr(check, "POLL_S", 0.01)
    assert check.check(root, state, since_seq=0, timeout=20)["verdict"] == "broken"
    monkeypatch.setenv("P5_TOOL_OUTPUT", "[]")
    monkeypatch.setenv("P5_TOOL_EXIT", "0")
    fixed = runner.run(root, state)
    assert len(fixed["checkers"]["ruff"]["fixed"]) == 1
    assert runner.current(state) == []


def test_detection_config_custom_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    (root / "pyproject.toml").write_text(
        "[tool.ruff]\n[tool.mypy]\n[tool.pyright]\n", encoding="utf-8"
    )
    (state / "checks.json").write_text(
        json.dumps(
            {
                "checkers": {"ruff": False},
                "custom": [
                    {
                        "name": "custom",
                        "command": ["example"],
                        "regex": r"(?P<path>.*):(?P<line>\d+):(?P<message>.*)",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: None)
    found = runner.detect(root, state)
    assert {item.name for item in found} == {"mypy", "pyright", "custom"}
    assert all(not item.available for item in found)
    assert parse("custom", "src.py:2:broken", found[-1].regex)[0]["message"] == "broken"


def test_warning_is_listed_without_becoming_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "eslint.config.js").write_text("", encoding="utf-8")
    (root / "src.py").write_text("def function():\n    return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("P5_TOOL_OUTPUT", SAMPLES["eslint"].replace('"severity":2', '"severity":1'))
    monkeypatch.setenv("P5_TOOL_EXIT", "0")
    runner.run(root, state)
    assert runner.current(state)[0]["severity"] == "warning"
    assert problems(state, root) == []


def test_cli_type_error_and_mcp_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio
    from typing import Any

    from encomm_synapse import cli
    from encomm_synapse.mcp_server import create_mcp_server

    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "mypy.ini").write_text("[mypy]\n", encoding="utf-8")
    (root / "src.py").write_text("def function():\n    return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("P5_TOOL_OUTPUT", SAMPLES["mypy"])
    monkeypatch.setattr(check, "SETTLE_S", 0.01)
    monkeypatch.setattr(check, "POLL_S", 0.01)
    assert (
        cli.main(["check", str(root), "--state-dir", str(state), "--json", "--timeout", "20"]) == 2
    )
    assert json.loads(capsys.readouterr().out)["problems"] == []
    server: Any = create_mcp_server(root, state, enable_gate=True)
    result = asyncio.run(server.call_tool("synapse_diagnostics", {"path": "src.py"}))
    assert result.structured_content["diagnostics"][0]["checker"] == "mypy"


def test_hub_runs_checks_on_start_and_non_node_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from encomm_synapse.paths import db_path
    from encomm_synapse.server.hub import create_hub_app
    from encomm_synapse.store import Store

    root, config = tmp_path / "repo", tmp_path / "config"
    root.mkdir()
    (root / "ruff.toml").write_text("", encoding="utf-8")
    (root / "src.py").write_text("def f(): return 1\n", encoding="utf-8")
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("P5_TOOL_OUTPUT", "[]")
    monkeypatch.setenv("P5_TOOL_EXIT", "0")
    with TestClient(create_hub_app(config), base_url="http://localhost") as client:
        project = client.post("/api/projects", json={"path": str(root)}).json()["id"]
        state = config / project
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if client.get(f"/api/projects/{project}/status").json()["status"] == "ready":
                break
            time.sleep(0.1)
        assert client.get(f"/api/projects/{project}/status").json()["status"] == "ready"

        def count() -> int:
            if not db_path(state).exists():
                return 0
            with Store(db_path(state)) as store:
                return sum(event.type == "checks.finished" for event in store.events_since(0))

        while time.monotonic() < deadline and count() < 1:
            time.sleep(0.1)
        assert count() >= 1
        (root / "ruff.toml").write_text("# changed\n", encoding="utf-8")
        while time.monotonic() < deadline and count() < 2:
            time.sleep(0.1)
        assert count() >= 2


def test_concurrent_initialization_keeps_every_event(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from encomm_synapse.paths import db_path
    from encomm_synapse.store import Store

    db = db_path(tmp_path / "state")
    barrier = Barrier(6)

    def append(index: int) -> None:
        barrier.wait(timeout=10)
        with Store(db) as store:
            store.append_event("check.concurrent", {"index": index})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(append, range(6)))
    with Store(db) as store:
        assert {event.payload["index"] for event in store.events_since(0)} == set(range(6))


def test_existing_events_survive_schema_rebuild(tmp_path: Path) -> None:
    import sqlite3

    from encomm_synapse.paths import db_path
    from encomm_synapse.store import Store

    db = db_path(tmp_path / "state")
    db.parent.mkdir()
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta VALUES ('schema_version', '1');
            CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
                                 type TEXT NOT NULL, payload TEXT NOT NULL);
            INSERT INTO events(ts, type, payload) VALUES ('2026-01-01T00:00:00+00:00', 'old', '{}');
        """)
    with Store(db) as store:
        assert [event.type for event in store.events_since(0)] == ["old"]
        assert store.append_event("new", {}).seq == 2


def test_mypy_fallback_and_custom_checker_run_in_shadow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    (root / "mypy.ini").write_text("[mypy]\nfiles = src.py\n", encoding="utf-8")
    (root / "src.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (state / "checks.json").write_text(
        json.dumps(
            {
                "custom": [
                    {
                        "name": "custom",
                        "command": ["custom-tool"],
                        "regex": r"(?P<path>.*):(?P<line>\d+):\s*(?P<message>.*)",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("P5_MYPY_FALLBACK", "1")
    monkeypatch.setenv("P5_TOOL_OUTPUT", "src.py:2: error: bad  [E1]")
    before = snapshot(root)
    result = runner.run(root, state)
    assert snapshot(root) == before
    calls = [
        json.loads(line) for line in (tmp_path / "log").read_text(encoding="utf-8").splitlines()
    ]
    assert len([call for call in calls if call["name"] == "mypy"]) == 2
    assert "src.py" in calls[0]["args"]
    assert Path(calls[-1]["cwd"]).is_relative_to(state)
    assert result["checkers"]["mypy"]["errors"] == 1
    assert result["checkers"]["custom"]["errors"] == 1


def test_checker_timeout_and_secret_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "ruff.toml").write_text("", encoding="utf-8")
    (root / "src.py").write_text("def f(): return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setattr(runner, "secrets", lambda _config: ["secret-value"])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    output_file = tmp_path / "output.txt"
    output_file.write_text(
        SAMPLES["ruff"].replace('"row":2', '"row":99').replace("bad", "secret-value"),
        encoding="utf-8",
    )
    monkeypatch.setenv("P5_TOOL_OUTPUT_FILE", str(output_file))
    report = runner.run(root, state)
    assert report["checkers"]["ruff"]["errors"] == 1
    row = runner.current(state)[0]
    assert row["node_id"] == "src.py"
    assert "secret-value" not in json.dumps(report)
    monkeypatch.setenv("P5_TOOL_SLEEP", "5")
    timed_out = runner.run(root, state, timeout=0.2)
    assert timed_out["checkers"]["ruff"]["error"] == "timeout"
    assert not (state / "tests.lock").exists()


def test_auto_test_retries_after_checker_lock_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from encomm_synapse.runner.run import RunBusyError, RunSummary, TestRunner
    from encomm_synapse.server.tests import TestService

    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_example.py").write_text("def test_example(): pass\n", encoding="utf-8")
    Indexer(root, state).index()
    called = 0
    done = threading.Event()

    def fake_run(self: TestRunner, **_kwargs: object) -> RunSummary:
        nonlocal called
        called += 1
        if called == 1:
            raise RunBusyError("busy")
        done.set()
        return RunSummary("run", "pytest", 0, 0, {}, [], None)

    monkeypatch.setattr(TestRunner, "run", fake_run)
    service = TestService(root, state)
    try:
        service.start(trigger="auto", selection=["tests/test_example.py::test_example"])
        assert done.wait(10)
        assert called == 2
    finally:
        service.stop()


def test_gradle_wrapper_runs_from_shadow_and_javac_text_parses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "build.gradle").write_text("", encoding="utf-8")
    wrapper = root / ("gradlew.bat" if os.name == "nt" else "gradlew")
    wrapper.write_text("fake", encoding="utf-8")
    (root / "src.java").write_text("class X {\n int value;\n}\n", encoding="utf-8")
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("P5_TOOL_OUTPUT", "src.java:2: error: bad")
    before = snapshot(root)
    result = runner.run(root, state)
    assert result["checkers"]["javac"]["errors"] == 1
    assert snapshot(root) == before
    call = json.loads((tmp_path / "log").read_text(encoding="utf-8"))
    assert Path(call["cwd"]).is_relative_to(state)
    assert call["name"] == str(wrapper)


def test_mypy_json_parser() -> None:
    text = json.dumps(
        {
            "file": "src.py",
            "line": 2,
            "column": 4,
            "severity": "warning",
            "code": "note",
            "message": "a warning",
        }
    )
    result = parse("mypy", text)[0]
    assert (result["severity"], result["line"], result["col"]) == ("warning", 2, 4)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("mypy", '{"file":"src.py","line":2,"severity":"note","message":"detail"}'),
        (
            "pyright",
            '{"generalDiagnostics":[{"file":"src.py","severity":"information","message":"detail"}]}',
        ),
        (
            "cargo-check",
            '{"reason":"compiler-message","message":{"level":"note","message":"detail","spans":[{"file_name":"src.py","line_start":2}]}}',
        ),
        (
            "eslint",
            '[{"filePath":"src.py","messages":[{"line":2,"severity":0,"message":"detail"}]}]',
        ),
    ],
)
def test_informational_messages_are_not_errors(name: str, text: str) -> None:
    assert parse(name, text) == []


def test_baseline_upgrade_reset_and_reappearance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.paths import db_path
    from encomm_synapse.store import Store

    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "ruff.toml").write_text("", encoding="utf-8")
    (root / "src.py").write_text("def function():\n    return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("P5_TOOL_OUTPUT", SAMPLES["ruff"])
    monkeypatch.setenv("P5_TOOL_EXIT", "1")
    # Simulate a run saved by an older version before baseline events existed.
    with monkeypatch.context() as legacy:
        legacy.setattr(runner, "_baselines", lambda *_args, **_kwargs: {})
        first = runner.run(root, state)
    # No baseline event exists yet: this also simulates upgrade of legacy state.
    with Store(db_path(state)) as store:
        assert not any(e.type == "checks.baseline" for e in store.events_since(0))
    assert runner.current(state)[0]["baseline"]
    assert problems(state, root) == []
    with Store(db_path(state)) as store:
        assert any(
            e.type == "checks.baseline" and e.payload["checkers"]["ruff"] == first["seq"]
            for e in store.events_since(0)
        )
    extra = json.loads(SAMPLES["ruff"])
    extra.append({**extra[0], "message": "new error"})
    monkeypatch.setenv("P5_TOOL_OUTPUT", json.dumps(extra))
    runner.run(root, state)
    assert len(problems(state, root)) == 1
    client = TestClient(create_app(root, state))
    assert client.post("/api/checks/reset-baseline").status_code == 200
    assert problems(state, root) == []
    assert all(row["baseline"] for row in runner.current(state))
    monkeypatch.setenv("P5_TOOL_OUTPUT", "[]")
    monkeypatch.setenv("P5_TOOL_EXIT", "0")
    runner.run(root, state)
    monkeypatch.setenv("P5_TOOL_OUTPUT", SAMPLES["ruff"])
    monkeypatch.setenv("P5_TOOL_EXIT", "1")
    runner.run(root, state)
    assert len(problems(state, root)) == 1


def test_legacy_baseline_without_findings_is_taken_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner's real state: an old baseline points at an early run, the errors later
    disappeared once (a broken checker run) and came back, so they looked new."""
    from encomm_synapse.paths import db_path
    from encomm_synapse.store import Store

    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "ruff.toml").write_text("", encoding="utf-8")
    (root / "src.py").write_text("def function():\n    return 1\n", encoding="utf-8")
    Indexer(root, state).index()
    monkeypatch.setattr(adapters, "resolve_tool", lambda tool: [sys.executable, str(FAKE), tool])
    monkeypatch.setenv("P5_TOOL_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("P5_TOOL_EXIT", "1")
    with monkeypatch.context() as legacy:
        legacy.setattr(runner, "_baselines", lambda *_args, **_kwargs: {})
        monkeypatch.setenv("P5_TOOL_OUTPUT", SAMPLES["ruff"])
        first = runner.run(root, state)
        monkeypatch.setenv("P5_TOOL_OUTPUT", "[]")
        monkeypatch.setenv("P5_TOOL_EXIT", "0")
        runner.run(root, state)
        monkeypatch.setenv("P5_TOOL_OUTPUT", SAMPLES["ruff"])
        monkeypatch.setenv("P5_TOOL_EXIT", "1")
        runner.run(root, state)
    with Store(db_path(state)) as store:
        store.append_event("checks.baseline", {"checkers": {"ruff": first["seq"]}})
    rows = runner.current(state)
    assert rows and all(row["baseline"] for row in rows)
    assert problems(state, root) == []
    with Store(db_path(state)) as store:
        latest = [e for e in store.events_since(0) if e.type == "checks.baseline"][-1]
    assert latest.payload["findings"]["ruff"]
    extra = json.loads(SAMPLES["ruff"])
    extra.append({**extra[0], "message": "new error"})
    monkeypatch.setenv("P5_TOOL_OUTPUT", json.dumps(extra))
    runner.run(root, state)
    assert len(problems(state, root)) == 1
