"""Offline fake-tool integration across all non-Python adapters."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.paths import db_path
from encomm_synapse.runner import adapters
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store

FAKE = Path(__file__).parent / "data" / "fake_tool.py"


def _write(root: Path, name: str, data: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8", newline="\n")


def _snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


@pytest.mark.parametrize(
    "tool", ["vitest", "jest", "maven", "gradle", "go", "cargo", "ctest", "rspec", "dotnet"]
)
def test_fake_toolchain_isolated_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    if tool in {"vitest", "jest"}:
        deps = {"vitest": "1"} if tool == "vitest" else {"jest": "1", "jest-junit": "1"}
        _write(root, "package.json", json.dumps({"devDependencies": deps}))
        code, test, classname, name = (
            "src/core.js",
            "src/example.test.js",
            "src/example.test.js",
            "testBad",
        )
        _write(root, code, "function broken() {\n  throw Error('broken');\n}\n")
        _write(root, test, "function testBad() {\n  broken();\n}\n")
    elif tool in {"maven", "gradle"}:
        _write(root, "pom.xml" if tool == "maven" else "build.gradle", "test")
        code, test, classname, name = (
            "src/main/java/sample/Example.java",
            "src/test/java/sample/ExampleTest.java",
            "sample.ExampleTest",
            "testBad",
        )
        _write(root, code, "class Example {\n int broken() { return 1; }\n}\n")
        _write(root, test, "class ExampleTest {\n void testBad() { }\n}\n")
    elif tool == "go":
        _write(root, "go.mod", "module example\n")
        code, test, classname, name = "p/core.go", "p/example_test.go", "example/p", "TestBad"
        _write(root, code, "package p\nfunc broken() int { return 1 }\n")
        _write(root, test, "package p\nfunc TestBad() { broken() }\n")
    elif tool == "cargo":
        _write(root, "Cargo.toml", '[package]\nname="example"\nversion="0.1.0"\n')
        code, test, classname, name = "src/lib.rs", "tests/example.rs", "tests.example", "test_bad"
        _write(root, code, "pub fn broken() -> i32 {\n  1\n}\n")
        _write(root, test, "fn test_bad() {\n  broken();\n}\n")
    elif tool == "ctest":
        _write(root, "CMakeLists.txt", "project(example)")
        code, test, classname, name = "src/core.c", "tests/example.c", "tests/example.c", "testBad"
        _write(root, code, "int broken() {\n return 1;\n}\n")
        _write(root, test, "int testBad() {\n return broken();\n}\n")
    elif tool == "rspec":
        _write(root, "Gemfile.lock", "rspec_junit_formatter")
        code, test, classname, name = (
            "lib/core.rb",
            "spec/example_spec.rb",
            "spec/example_spec.rb",
            "test_bad",
        )
        _write(root, code, "def broken\n  raise 'broken'\nend\n")
        _write(root, test, "def test_bad\n  broken\nend\n")
    else:
        _write(root, "Example.csproj", "<Project />")
        code, test, classname, name = (
            "src/Core.cs",
            "tests/ExampleTests.cs",
            "ExampleTests",
            "TestBad",
        )
        _write(root, code, "class Core {\n int Broken() { return 1; }\n}\n")
        _write(root, test, "class ExampleTests {\n void TestBad() { }\n}\n")
    log = tmp_path / "invocations.jsonl"
    monkeypatch.setenv("P2A_FAKE_LOG", str(log))
    monkeypatch.setenv("P2A_FAKE_CLASS", classname)
    monkeypatch.setenv("P2A_FAKE_NAME", name)
    monkeypatch.setenv("P2A_FAKE_FRAME", f"{code}:{1 if tool == 'ctest' else 2}: broken")
    monkeypatch.setattr(adapters, "resolve_tool", lambda name: [sys.executable, str(FAKE), name])
    Indexer(root, state).index()
    before = _snapshot(root)
    result = TestRunner(root, state).run()
    assert _snapshot(root) == before
    assert result.error is None
    assert (result.totals["tests"], result.totals["failed"]) == (1, 1)
    failure = result.failures[0]
    assert failure["test_id"].startswith(test + "::")
    assert failure["failure_path"][0] == failure["test_id"]
    assert failure["failure_path"][-1].startswith(code + "::")
    with Store(db_path(state)) as store:
        event = store.latest_event("suspicion.updated")
    assert event is not None
    assert event.payload["suspects"][0]["node_id"].startswith(code + "::")
    assert event.payload["suspects"][0]["score"] == 0.0
    all_calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    initial_count = 3 if tool == "ctest" else 1
    assert len(all_calls) == initial_count * 2
    calls = all_calls[:initial_count]
    rerun_calls = all_calls[initial_count:]
    assert [call["tool"] for call in rerun_calls] == [call["tool"] for call in calls]
    if tool in {"maven", "gradle"}:
        assert Path(rerun_calls[-1]["cwd"]).is_relative_to(state.resolve() / "reruns")
    else:
        assert Path(rerun_calls[-1]["cwd"]) == root.resolve()
    final_args = calls[-1]["args"]
    if tool not in {"maven", "gradle"}:
        assert Path(calls[-1]["cwd"]) == root.resolve()
    if tool in {"jest", "vitest"}:
        assert calls[-1]["env"]["npm_config_offline"] == "true"
        assert Path(calls[-1]["env"]["npm_config_cache"]) == state.resolve() / "npm-cache"
    if tool == "vitest":
        assert final_args[:3] == ["vitest", "run", "--reporter=junit"]
        assert final_args[3] == "--no-cache"
        assert final_args[4].startswith("--outputFile=" + str(state.resolve()))
        assert calls[-1]["env"]["VITEST_FS_MODULE_CACHE"] == "false"
    elif tool == "jest":
        assert final_args[:4] == ["jest", "--ci", "--reporters=default", "--reporters=jest-junit"]
        assert final_args[4].startswith("--cacheDirectory=" + str(state.resolve()))
    elif tool == "maven":
        assert final_args == ["-B", "-q", "-o", "test", "-Dmaven.test.failure.ignore=true"]
    elif tool == "gradle":
        assert final_args == ["test", "--continue", "--offline"]
    elif tool == "go":
        assert final_args == ["test", "-json", "./..."]
        assert calls[-1]["env"]["GOPROXY"] == "off"
        assert Path(calls[-1]["env"]["GOCACHE"]) == state.resolve() / "go-cache"
    elif tool == "cargo":
        assert final_args == ["test", "--no-fail-fast", "--locked"]
    elif tool == "ctest":
        assert final_args[0] == "--test-dir"
        assert Path(final_args[1]) == state.resolve() / "cmake-build"
        assert final_args[2] == "--output-junit"
        assert final_args[3].startswith(str(state.resolve()))
        assert final_args[4:] == ["-C", "Debug"]
    elif tool == "rspec":
        assert final_args[:5] == ["exec", "rspec", "--format", "RspecJunitFormatter", "--out"]
        assert final_args[5].startswith(str(state.resolve()))
        assert calls[-1]["env"]["BUNDLE_FROZEN"] == "true"
        assert Path(calls[-1]["env"]["BUNDLE_APP_CONFIG"]) == state.resolve() / "bundle"
    else:
        assert final_args[:3] == ["test", "--no-restore", "--artifacts-path"]
        assert Path(final_args[3]) == state.resolve() / "dotnet"
        assert final_args[-2] == "--results-directory"
        assert Path(final_args[-1]) == state.resolve() / "trx"
    if tool in {"maven", "gradle"}:
        assert Path(calls[-1]["cwd"]) == state.resolve() / "shadow"
        assert list((state / "shadow").glob("**/TEST-example.xml"))
    elif tool == "ctest":
        assert [call["tool"] for call in calls] == ["cmake", "cmake", "ctest"]
        configure = calls[0]["args"]
        assert configure[0] == "-S"
        assert Path(configure[1]) == root.resolve()
        assert configure[2] == "-B"
        assert Path(configure[3]) == state.resolve() / "cmake-build"
        assert configure[4:] == ["-DFETCHCONTENT_FULLY_DISCONNECTED=ON"]
        build = calls[1]["args"]
        assert build[0] == "--build"
        assert Path(build[1]) == state.resolve() / "cmake-build"
        assert build[2:] == ["--config", "Debug"]
        assert (state / "cmake-build" / "built.txt").is_file()
    elif tool == "cargo":
        assert Path(calls[-1]["env"]["CARGO_TARGET_DIR"]) == state.resolve() / "cargo-target"
        assert calls[-1]["env"]["CARGO_NET_OFFLINE"] == "true"
    elif tool == "jest":
        assert calls[-1]["env"]["JEST_JUNIT_OUTPUT_FILE"].startswith(str(state.resolve()))


def test_status_lists_available_and_missing_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    _write(root, "go.mod", "module example")
    _write(root, "Cargo.toml", "[package]")
    monkeypatch.setattr(
        adapters, "resolve_tool", lambda name: [sys.executable] if name == "go" else None
    )
    payload = TestClient(create_app(root, state)).get("/api/tests/status").json()
    assert payload["adapters"] == [
        {"name": "go", "mode": "in_place", "available": True},
        {"name": "cargo", "mode": "in_place", "available": False},
    ]


def test_state_inside_target_is_rejected_before_writing(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    state = root / "state"
    with pytest.raises(ValueError, match="outside the target"):
        TestRunner(root, state).run()
    assert not state.exists()


def test_multiple_adapters_continue_after_a_missing_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    _write(root, "go.mod", "module example")
    _write(root, "Cargo.toml", "[package]")
    _write(root, "p/core.go", "package p\nfunc broken() int { return 1 }\n")
    _write(root, "p/core_test.go", "package p\nfunc TestBad() { broken() }\n")
    monkeypatch.setenv("P2A_FAKE_LOG", str(tmp_path / "calls"))
    monkeypatch.setenv("P2A_FAKE_CLASS", "example/p")
    monkeypatch.setenv("P2A_FAKE_NAME", "TestBad")
    monkeypatch.setenv("P2A_FAKE_FRAME", "p/core.go:2: broken")
    monkeypatch.setattr(
        adapters,
        "resolve_tool",
        lambda name: [sys.executable, str(FAKE), name] if name == "go" else None,
    )
    Indexer(root, state).index()
    result = TestRunner(root, state).run()
    assert result.totals["failed"] == 1
    assert result.error == "cargo: cargo not found"
    with Store(db_path(state)) as store:
        event = store.latest_event("test.run.finished")
    assert event is not None
    assert event.payload["adapter_errors"] == {"cargo": "cargo not found"}


def test_multiple_available_adapters_are_merged_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    _write(root, "go.mod", "module example")
    _write(root, "Cargo.toml", "[package]")
    _write(root, "p/core.go", "package p\nfunc broken() int { return 1 }\n")
    _write(root, "p/core_test.go", "package p\nfunc TestBad() { broken() }\n")
    monkeypatch.setenv("P2A_FAKE_LOG", str(tmp_path / "calls"))
    monkeypatch.setenv("P2A_FAKE_CLASS", "example/p")
    monkeypatch.setenv("P2A_FAKE_NAME", "TestBad")
    monkeypatch.setenv("P2A_FAKE_FRAME", "p/core.go:2: broken")
    monkeypatch.setattr(adapters, "resolve_tool", lambda name: [sys.executable, str(FAKE), name])
    Indexer(root, state).index()
    result = TestRunner(root, state).run()
    assert (result.totals["tests"], result.totals["failed"]) == (2, 2)
    calls = [
        json.loads(line) for line in (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    ]
    assert [call["tool"] for call in calls] == ["go", "cargo", "go", "cargo"]
    with Store(db_path(state)) as store:
        events = store.events_since(0)
    assert sum(event.type == "test.run.started" for event in events) == 1
    assert sum(event.type == "test.run.finished" for event in events) == 1


def test_go_selected_tests_run_once_per_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    _write(root, "go.mod", "module example")
    _write(root, "p/core.go", "package p\nfunc broken() int { return 1 }\n")
    _write(root, "p/core_test.go", "package p\nfunc TestBad() { broken() }\n")
    monkeypatch.setenv("P2A_FAKE_LOG", str(tmp_path / "calls"))
    monkeypatch.setenv("P2A_FAKE_CLASS", "example/p")
    monkeypatch.setenv("P2A_FAKE_NAME", "TestBad")
    monkeypatch.setenv("P2A_FAKE_FRAME", "p/core.go:2: broken")
    monkeypatch.setattr(adapters, "resolve_tool", lambda name: [sys.executable, str(FAKE), name])
    Indexer(root, state).index()
    TestRunner(root, state).run(trigger="auto", selection=["p/core_test.go::TestBad"])
    calls = [
        json.loads(line) for line in (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    ]
    assert calls[0]["args"] == ["test", "-json", "./p", "-run", "^(TestBad)$"]


def test_build_step_failure_is_logged_and_other_adapters_continue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    _write(root, "CMakeLists.txt", "project(example)")
    _write(root, "Example.csproj", "<Project />")
    _write(root, "src/Core.cs", "class Core {\n int Broken() { return 1; }\n}\n")
    _write(root, "tests/ExampleTests.cs", "class ExampleTests {\n void TestBad() { }\n}\n")
    monkeypatch.setenv("P2A_FAKE_LOG", str(tmp_path / "calls"))
    monkeypatch.setenv("P2A_FAKE_CLASS", "ExampleTests")
    monkeypatch.setenv("P2A_FAKE_NAME", "TestBad")
    monkeypatch.setenv("P2A_FAKE_FRAME", "src/Core.cs:2: broken")
    monkeypatch.setenv("P2A_FAIL_BUILD", "1")
    monkeypatch.setattr(adapters, "resolve_tool", lambda name: [sys.executable, str(FAKE), name])
    Indexer(root, state).index()
    result = TestRunner(root, state).run()
    assert result.totals["failed"] == 1
    assert "configure failed deliberately" in (result.error or "")
    assert "configure failed deliberately" in (state / f"test-{result.run_id}.log").read_text(
        encoding="utf-8"
    )


def test_auto_full_run_is_skipped_when_known_tests_exceed_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    _write(root, "CMakeLists.txt", "project(example)")
    _write(root, "tests/example.c", "int testBad() { return 1; }\n")
    monkeypatch.setattr(adapters, "resolve_tool", lambda name: [sys.executable, str(FAKE), name])
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        store.set_test_statuses(
            [(f"tests/example.c::test{i}", "passed", "old", "now", None) for i in range(301)]
        )
    result = TestRunner(root, state).run(trigger="auto", selection=["tests/example.c::testBad"])
    assert result.totals["tests"] == 0
    with Store(db_path(state)) as store:
        event = store.latest_event("test.selection.skipped")
    assert event is not None
    assert (event.payload["adapter"], event.payload["count"]) == ("ctest", 301)
