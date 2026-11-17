"""Tests for test-id conversion, coverage mapping, affected-test selection and Ochiai."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path, PurePosixPath

import pytest

from encomm_synapse.analysis import (
    Selection,
    combined_key,
    select_tests,
    suspects,
    to_graph_test_id,
    to_pytest_node_id,
)
from encomm_synapse.bench import _ranks
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.model import Edge, Node
from encomm_synapse.paths import db_path
from encomm_synapse.runner.run import TestRunner, _hit_node
from encomm_synapse.server.tests import TestService
from encomm_synapse.store import FileRecord, Store

FIXTURES = Path(__file__).parent / "fixtures"


def _add_file(state: Path, path: str, symbols: list[tuple[str, int, int]]) -> None:
    """Store one file node plus the given ``(qualname, start, end)`` definitions."""
    file_node = Node(
        id=path,
        kind="file",
        lang="python",
        path=path,
        name=PurePosixPath(path).name,
        qualname="",
        start_line=1,
        end_line=400,
    )
    nodes = [file_node]
    for qualname, start, end in symbols:
        nodes.append(
            Node(
                id=f"{path}::{qualname}",
                kind="method" if "." in qualname else "function",
                lang="python",
                path=path,
                name=qualname.rsplit(".", 1)[-1],
                qualname=qualname,
                start_line=start,
                end_line=end,
            )
        )
    with Store(db_path(state)) as store:
        store.replace_file(
            FileRecord(path=path, lang="python", sha256="0" * 64, size=1, line_count=400),
            nodes,
            [],
            [],
            {node.id: "0" * 64 for node in nodes},
        )


def _add_edges(state: Path, edges: list[tuple[str, str]]) -> None:
    with Store(db_path(state)) as store:
        store.add_edges(
            [Edge(src=src, dst=dst, kind="calls", confidence=1.0) for src, dst in edges]
        )
        store.commit()


def _add_coverage(state: Path, coverage: dict[str, list[str]]) -> None:
    with Store(db_path(state)) as store:
        store.replace_coverage(coverage)


def test_test_id_conversions_both_ways() -> None:
    assert to_graph_test_id("tests/test_x.py::test_plain") == "tests/test_x.py::test_plain"
    assert (
        to_graph_test_id("tests/test_x.py::TestA::test_inner")
        == "tests/test_x.py::TestA.test_inner"
    )
    assert to_graph_test_id("tests/test_x.py::test_param[1]") == "tests/test_x.py::test_param"
    assert (
        to_graph_test_id("tests/test_x.py::test_param[case::one]") == "tests/test_x.py::test_param"
    )
    assert (
        to_pytest_node_id("tests/test_x.py::TestA.test_inner")
        == "tests/test_x.py::TestA::test_inner"
    )
    assert (
        to_pytest_node_id("tests/test_x.py::TestA.Inner.test_inner")
        == "tests/test_x.py::TestA::Inner::test_inner"
    )
    assert to_pytest_node_id("tests/test_x.py::test_plain") == "tests/test_x.py::test_plain"


def test_trace_hits_prefer_the_innermost_node_and_fall_back_to_decorators() -> None:
    path = "src/mod.py"
    nodes = [
        Node(
            id=path,
            kind="file",
            lang="python",
            path=path,
            name="mod.py",
            qualname="",
            start_line=1,
            end_line=90,
        ),
        Node(
            id="src/mod.py::outer",
            kind="function",
            lang="python",
            path=path,
            name="outer",
            qualname="outer",
            start_line=4,
            end_line=40,
        ),
        Node(
            id="src/mod.py::outer.inner",
            kind="method",
            lang="python",
            path=path,
            name="inner",
            qualname="outer.inner",
            start_line=12,
            end_line=20,
        ),
        Node(
            id="src/mod.py::decorated",
            kind="function",
            lang="python",
            path=path,
            name="decorated",
            qualname="decorated",
            start_line=50,
            end_line=60,
        ),
    ]
    assert _hit_node(nodes, 13) == "src/mod.py::outer.inner"
    assert _hit_node(nodes, 38) == "src/mod.py::outer"
    assert _hit_node(nodes, 47) == "src/mod.py::decorated"
    assert _hit_node(nodes, 61) is None


def test_static_selection_stops_after_six_steps(tmp_path: Path) -> None:
    state = tmp_path / "state"
    chain = [f"src/mod.py::c{index}" for index in range(7)]
    _add_file(
        state,
        "src/mod.py",
        [(f"c{index}", 10 + index * 10, 15 + index * 10) for index in range(7)],
    )
    _add_file(
        state,
        "tests/test_mod.py",
        [("test_six", 1, 3), ("test_seven", 5, 7)],
    )
    _add_edges(
        state,
        [(chain[index + 1], chain[index]) for index in range(6)]
        + [
            ("tests/test_mod.py::test_six", "src/mod.py::c5"),
            ("tests/test_mod.py::test_seven", "src/mod.py::c6"),
        ],
    )

    selection = select_tests(state, ["src/mod.py::c0"])
    assert selection == Selection(test_ids=["tests/test_mod.py::test_six"], source="static")


def test_selection_sources_cover_coverage_static_and_mixed(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _add_file(state, "src/mod.py", [("covered", 1, 5), ("uncovered", 10, 15), ("lonely", 20, 25)])
    _add_file(
        state,
        "tests/test_mod.py",
        [("test_covered", 1, 3), ("test_static", 5, 7), ("test_lonely", 9, 11)],
    )
    _add_edges(state, [("tests/test_mod.py::test_static", "src/mod.py::uncovered")])
    _add_coverage(state, {"tests/test_mod.py::test_covered": ["src/mod.py::covered"]})

    covered = select_tests(state, ["src/mod.py::covered"])
    assert (covered.test_ids, covered.source) == (["tests/test_mod.py::test_covered"], "coverage")

    static = select_tests(state, ["src/mod.py::uncovered"])
    assert (static.test_ids, static.source) == (["tests/test_mod.py::test_static"], "static")

    mixed = select_tests(state, ["src/mod.py::covered", "src/mod.py::uncovered"])
    assert mixed.test_ids == ["tests/test_mod.py::test_covered", "tests/test_mod.py::test_static"]
    assert mixed.source == "mixed"

    lonely = select_tests(state, ["src/mod.py::lonely"])
    assert lonely == Selection(test_ids=[], source="none")


def test_changed_tests_select_themselves_by_coverage_or_static(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _add_file(state, "src/mod.py", [("used", 1, 5)])
    _add_file(state, "tests/test_mod.py", [("test_one", 1, 3)])
    changed = ["tests/test_mod.py::test_one"]

    without_coverage = select_tests(state, changed)
    assert (without_coverage.test_ids, without_coverage.source) == (changed, "static")

    _add_coverage(state, {"tests/test_mod.py::test_one": ["src/mod.py::used"]})
    with_coverage = select_tests(state, changed)
    assert (with_coverage.test_ids, with_coverage.source) == (changed, "coverage")


def test_too_many_selected_tests_are_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "conftest.py").write_text("", encoding="utf-8")
    state = tmp_path / "state"
    _add_file(state, "src/mod.py", [("hot", 1, 5)])
    _add_file(
        state,
        "tests/test_many.py",
        [(f"test_case{index}", 10 + index, 12 + index) for index in range(301)],
    )
    _add_coverage(
        state,
        {f"tests/test_many.py::test_case{index}": ["src/mod.py::hot"] for index in range(301)},
    )
    monkeypatch.setattr("encomm_synapse.server.tests.AUTO_RUN_DELAY_S", 0.01)

    service = TestService(root, state)
    try:
        service.notify_change(["src/mod.py::hot"])
        deadline = time.monotonic() + 10
        skipped = None
        while time.monotonic() < deadline and skipped is None:
            with Store(db_path(state)) as store:
                event = store.latest_event("test.selection.skipped")
            skipped = event.payload if event is not None else None
            if skipped is None:
                time.sleep(0.02)
        assert skipped is not None
        assert skipped["count"] == 301
        assert skipped["source"] == "coverage"
        assert skipped["reason"] == "too many tests; run manually"
        with Store(db_path(state)) as store:
            assert store.latest_event("test.run.started") is None
    finally:
        service.stop()


def test_python_below_3_12_runs_untraced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "work" / "py_failing"
    shutil.copytree(FIXTURES / "py_failing", root)
    state = tmp_path / "state"
    Indexer(root, state).index()
    monkeypatch.setattr(
        "encomm_synapse.runner.run._supports_tracing", lambda _python, _state: False
    )

    summary = TestRunner(root, state).run()

    assert summary.traced is False
    assert summary.totals["tests"] == 3
    with Store(db_path(state)) as store:
        assert store.coverage_counts() == (0, 0)
    assert list(state.glob("trace-*.json")) == []


def test_current_failure_proximity_and_benchmark_ranking_agree(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _add_file(state, "src/mod.py", [("alpha", 1, 4), ("beta", 6, 9), ("gamma", 11, 14)])
    _add_file(state, "tests/test_mod.py", [("test_one", 1, 3), ("test_two", 5, 7)])
    alpha, beta, gamma = (f"src/mod.py::{name}" for name in ("alpha", "beta", "gamma"))
    test_one, test_two = (f"tests/test_mod.py::{name}" for name in ("test_one", "test_two"))
    failures = [
        {"test_id": test_one, "failure_path": [alpha, beta, gamma]},
        {"test_id": test_two, "failure_path": [beta, alpha]},
    ]
    with Store(db_path(state)) as store:
        store.replace_coverage({test_one: [alpha, beta, gamma], test_two: [alpha, beta, gamma]})
        store.set_test_statuses(
            [
                (test_one, "failed", "one", "now", json.dumps(failures[0])),
                (test_two, "failed", "one", "now", json.dumps(failures[1])),
            ]
        )
    ranked = suspects(state)
    assert [(item.node_id, item.proximity) for item in ranked] == [
        (alpha, 1.0),
        (gamma, 1.0),
        (beta, 0.5),
    ]
    assert combined_key(ranked[0].score, ranked[0].proximity) == combined_key(
        ranked[1].score, ranked[1].proximity
    )
    assert _ranks(state, alpha, failures)[1] == 2  # pessimistic tie
    assert _ranks(state, beta, failures)[1] == 3

    with Store(db_path(state)) as store:
        store.set_test_statuses([(test_two, "passed", "two", "later", None)])
    ranked = suspects(state)
    assert [(item.node_id, item.proximity) for item in ranked] == [
        (gamma, 1.0),
        (beta, 0.5),
        (alpha, 0.333333),
    ]
    assert _ranks(state, alpha, [failures[0]])[1] == 3

    with Store(db_path(state)) as store:
        store.set_test_statuses([(test_one, "passed", "three", "later", None)])
    assert suspects(state) == []
