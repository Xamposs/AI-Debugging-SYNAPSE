"""Tests for adapters, test identity, JUnit runs and run-file retention."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from encomm_synapse.model import Node
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import TestConfig, detect_adapter, load_config, save_config
from encomm_synapse.runner.run import NO_ADAPTER, RunBusyError, RunLock, TestRunner
from encomm_synapse.store import FileRecord, Store


def _config(state: Path, command: list[str] | None, auto_run: bool = False) -> None:
    save_config(state, TestConfig(command=command, auto_run=auto_run, timeout_s=30.0))


def _graph(state: Path, path: str, lang: str, qualnames: list[str]) -> None:
    file_node = Node(
        id=path,
        kind="file",
        lang=lang,
        path=path,
        name=path.rsplit("/", 1)[-1],
        qualname="",
        start_line=1,
        end_line=50,
    )
    nodes = [file_node]
    for qualname in qualnames:
        nodes.append(
            Node(
                id=f"{path}::{qualname}",
                kind="method" if "." in qualname else "function",
                lang=lang,
                path=path,
                name=qualname.rsplit(".", 1)[-1],
                qualname=qualname,
                start_line=1,
                end_line=50,
            )
        )
    with Store(db_path(state)) as store:
        store.replace_file(
            FileRecord(path=path, lang=lang, sha256="0" * 64, size=1, line_count=50),
            nodes,
            [],
            [],
            {node.id: "0" * 64 for node in nodes},
        )


def test_pytest_is_detected_by_conftest(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "conftest.py").write_text("", encoding="utf-8")

    adapter = detect_adapter(root, TestConfig())
    assert adapter is not None
    assert adapter.name == "pytest"
    assert adapter.env == {"PYTHONDONTWRITEBYTECODE": "1"}

    junit = tmp_path / "junit.xml"
    command, env = adapter.resolve(junit)
    assert command[0] == sys.executable
    assert command[1:4] == ["-m", "pytest", "-p"]
    assert command[-1] == f"--junitxml={junit}"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_vitest_needs_npx_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "package.json").write_text(
        json.dumps({"devDependencies": {"vitest": "^3.0.0"}}), encoding="utf-8"
    )

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert detect_adapter(root, TestConfig()) is None

    monkeypatch.setattr(shutil, "which", lambda _name: "/opt/bin/npx")
    adapter = detect_adapter(root, TestConfig())
    assert adapter is not None
    assert adapter.name == "vitest"
    command, _env = adapter.resolve(tmp_path / "j.xml")
    assert command[0] == "/opt/bin/npx"
    assert command[-1] == f"--outputFile={tmp_path / 'j.xml'}"


def test_empty_folder_has_no_adapter(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    assert detect_adapter(root, TestConfig()) is None

    summary = TestRunner(root, tmp_path / "state").run()
    assert summary.adapter is None
    assert summary.error == NO_ADAPTER
    assert summary.totals == {"tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}


def test_configured_command_substitutes_placeholders(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    state = tmp_path / "state"
    _config(state, ["{python}", "-c", "pass", "{junit}"])

    config = load_config(state)
    assert config.command == ["{python}", "-c", "pass", "{junit}"]
    assert config.timeout_s == 30.0
    adapter = detect_adapter(root, config)
    assert adapter is not None
    assert adapter.name == "custom"

    junit = tmp_path / "out.xml"
    command, _env = adapter.resolve(junit)
    assert command[0] == sys.executable
    assert command[-1] == str(junit)


def test_a_run_without_junit_reports_an_error(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    state = tmp_path / "state"
    _config(state, [sys.executable, "-c", "pass"])

    summary = TestRunner(root, state).run()

    assert summary.adapter == "custom"
    assert summary.exit_code == 0
    assert summary.totals == {"tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    assert summary.error == "the test run produced no JUnit report"
    assert (state / f"test-{summary.run_id}.log").is_file()
    assert [path.name for path in root.iterdir()] == []


def test_selection_is_not_silently_ignored_by_custom_runner(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    state = tmp_path / "state"
    _config(state, [sys.executable, "-c", "raise SystemExit(42)"])
    summary = TestRunner(root, state).run(selection=["test_example"])
    assert summary.exit_code is None
    assert summary.error == "selective test runs are only supported for pytest"
    assert list(state.glob("test-*.log")) == []


def test_a_time_limit_stops_an_automatic_run_and_reports_it(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    state = tmp_path / "state"
    save_config(
        state,
        TestConfig(
            command=[sys.executable, "-c", "import time; time.sleep(30)"],
            timeout_s=0.3,
        ),
    )

    started = time.monotonic()
    summary = TestRunner(root, state).run(trigger="auto")

    assert time.monotonic() - started < 15
    assert summary.exit_code is None
    assert summary.totals == {"tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    assert summary.error == "stopped after 0.3 s (time limit)"


def test_only_the_newest_five_runs_are_kept(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    now = 1_700_000_000
    for index in range(6):
        for name in (f"junit-old{index}.xml", f"test-old{index}.log"):
            target = state / name
            target.write_text("", encoding="utf-8")
            stamp = now - index * 60
            os.utime(target, (stamp, stamp))

    _config(state, [sys.executable, "-c", "pass"])
    TestRunner(root, state).run()

    assert not (state / "junit-old5.xml").exists()
    assert not (state / "test-old5.log").exists()
    assert not (state / "junit-old4.xml").exists()
    assert len(list(state.glob("junit-*.xml"))) == 4
    assert len(list(state.glob("test-*.log"))) == 5


_JUNIT = (
    '<testsuites><testsuite name="s">'
    '<testcase classname="tests.test_mod" name="test_simple">'
    '<failure message="boom">plain</failure></testcase>'
    '<testcase classname="tests.test_mod.TestCls" name="test_inner">'
    '<failure message="boom">plain</failure></testcase>'
    '<testcase classname="tests.test_mod" name="test_param[case-1]">'
    '<failure message="boom">plain</failure></testcase>'
    '<testcase classname="src/math.test.ts" name="clamps">'
    '<failure message="boom">plain</failure></testcase>'
    "</testsuite></testsuites>"
)
_WRITE = (
    "import pathlib, sys\npathlib.Path(sys.argv[1]).write_text(sys.argv[2], encoding='utf-8')\n"
)


def test_test_identity_rules(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    state = tmp_path / "state"
    _graph(
        state, "tests/test_mod.py", "python", ["test_simple", "TestCls.test_inner", "test_param"]
    )
    _graph(state, "src/math.test.ts", "typescript", ["clamps"])
    _config(state, [sys.executable, "-c", _WRITE, "{junit}", _JUNIT])

    summary = TestRunner(root, state).run()

    assert [failure["test_id"] for failure in summary.failures] == [
        "tests/test_mod.py::test_simple",
        "tests/test_mod.py::TestCls.test_inner",
        "tests/test_mod.py::test_param",
        "src/math.test.ts::clamps",
    ]
    assert [failure["status"] for failure in summary.failures] == ["failed"] * 4
    assert all(failure["failure_path"] == [failure["test_id"]] for failure in summary.failures)
    assert summary.totals["failed"] == 4


def test_run_lock_stale_busy_and_exception_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    state = tmp_path / "state"
    _config(state, [sys.executable, "-c", "pass"])
    lock = state / "tests.lock"
    lock.write_text("old", encoding="utf-8")
    old = time.time() - 1000
    os.utime(lock, (old, old))
    runner = TestRunner(root, state)
    runner.run()
    assert not lock.exists()
    lock.write_text("held", encoding="utf-8")
    with pytest.raises(RunBusyError):
        runner.run()
    lock.unlink()

    def fail(*args: object, **kwargs: object) -> None:
        assert lock.exists()
        raise RuntimeError("deliberate")

    monkeypatch.setattr(runner, "_run", fail)
    with pytest.raises(RuntimeError, match="deliberate"):
        runner.run()
    assert not lock.exists()


def test_competing_stale_lock_reclaims_have_one_winner(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    lock = state / "tests.lock"
    lock.write_text("old", encoding="utf-8")
    old = time.time() - 1000
    os.utime(lock, (old, old))
    barrier = threading.Barrier(2)

    def acquire(run_id: str) -> bool:
        contender = RunLock(state, run_id, 30)
        barrier.wait(timeout=10)
        try:
            contender.acquire()
        except RunBusyError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(acquire, ["one", "two"]))
    assert sorted(outcomes) == [False, True]
