"""Isolation and baseline selection for mutation benchmarking."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

import encomm_synapse.bench as bench
from encomm_synapse.model import Node
from encomm_synapse.runner.run import RunSummary, TestRunner

FIXTURE = Path(__file__).parent / "fixtures" / "py_bench"
TAX_SITE = "shop/pricing.py:15:20:constant"


def _fixture(tmp_path: Path) -> Path:
    root = tmp_path / "target"
    shutil.copytree(FIXTURE, root)
    return root


def _only(monkeypatch: pytest.MonkeyPatch, keep: set[str]) -> None:
    original = bench._sites

    def sites(root: Path, nodes: list[Node], scope: str | None) -> list[bench.Site]:
        return [item for item in original(root, nodes, scope) if item.id in keep]

    monkeypatch.setattr(bench, "_sites", sites)


def test_copy_precedes_original_on_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _fixture(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(FIXTURE.resolve()))
    _only(monkeypatch, {TAX_SITE})
    report = bench.run_benchmark(root, tmp_path / "state")
    assert len(report.mutants) == 1
    mutant = report.mutants[0]
    assert (mutant.id, mutant.original, mutant.mutated, mutant.status) == (
        TAX_SITE,
        "24",
        "25",
        "detected",
    )


def test_exception_is_recorded_and_copy_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _fixture(tmp_path)
    _only(monkeypatch, {TAX_SITE})
    run = TestRunner.run
    cleanup = shutil.rmtree
    observed: list[bytes] = []

    def fail_mutant(self: TestRunner, *args: Any, **kwargs: Any) -> RunSummary:
        if kwargs.get("trigger") == "bench":
            assert (self.root / "shop" / "pricing.py").read_bytes() != (
                root / "shop" / "pricing.py"
            ).read_bytes()
            raise RuntimeError("injected run failure")
        return run(self, *args, **kwargs)

    def record_before_cleanup(path: Path, *args: Any, **kwargs: Any) -> None:
        if path.name == "repo":
            observed.append((path / "shop" / "pricing.py").read_bytes())
        cleanup(path, *args, **kwargs)

    monkeypatch.setattr(TestRunner, "run", fail_mutant)
    monkeypatch.setattr(shutil, "rmtree", record_before_cleanup)
    report = bench.run_benchmark(root, tmp_path / "state")
    assert report.mutants[0].status == "error"
    assert "injected run failure" in (report.mutants[0].error or "")
    assert observed == [(root / "shop" / "pricing.py").read_bytes()]


def test_uncovered_and_baseline_failures_are_excluded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _fixture(tmp_path)
    pricing = root / "shop" / "pricing.py"
    pricing.write_text(
        pricing.read_text(encoding="utf-8") + "\n\ndef unused():\n    return 42\n", encoding="utf-8"
    )
    test_file = root / "tests" / "test_shop.py"
    test_file.write_text(
        test_file.read_text(encoding="utf-8")
        + "\n\ndef test_existing_failure():\n    tax(100)\n    assert False\n"
        + "\nimport pytest\n\n@pytest.mark.parametrize('n', [0, 1])\n"
        + "def test_mixed_cases(n):\n    tax(100)\n    assert n == 1\n",
        encoding="utf-8",
    )
    original = bench._sites

    def select(root: Path, nodes: list[Node], scope: str | None) -> list[bench.Site]:
        return [
            item
            for item in original(root, nodes, scope)
            if item.id == TAX_SITE or item.node_id.endswith("::unused")
        ]

    monkeypatch.setattr(bench, "_sites", select)
    report = bench.run_benchmark(root, tmp_path / "state", include_uncovered=True)
    assert report.baseline_totals["failed"] == 2
    unused = next(item for item in report.mutants if item.node_id.endswith("::unused"))
    assert unused.status == "uncovered"
    tax = next(item for item in report.mutants if item.id == TAX_SITE)
    assert tax.status == "detected"
    assert all("test_existing_failure" not in test_id for test_id in tax.tests_run)
    assert all("test_mixed_cases" not in test_id for test_id in tax.tests_run)


def test_state_must_be_outside_target(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    with pytest.raises(ValueError, match="outside the target"):
        bench.run_benchmark(root, root / "state")
    assert not (root / "state").exists()


def test_no_baseline_coverage_is_an_error_and_copy_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _fixture(tmp_path)

    def no_coverage(self: TestRunner, *args: Any, **kwargs: Any) -> RunSummary:
        return RunSummary(
            run_id="baseline",
            adapter="pytest",
            exit_code=0,
            duration_ms=0,
            totals={"tests": 1, "passed": 1, "failed": 0, "errors": 0, "skipped": 0},
            failures=[],
            error=None,
            traced=True,
        )

    monkeypatch.setattr(TestRunner, "run", no_coverage)
    state = tmp_path / "state"
    with pytest.raises(RuntimeError, match="no coverage rows"):
        bench.run_benchmark(root, state)
    assert not list((state / "bench").glob("*/repo"))


def test_sites_use_utf8_byte_offsets(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "code.py").write_text("def f():\n    return 'λ' and 3\n", encoding="utf-8")
    node = Node(
        id="code.py::f",
        kind="function",
        lang="python",
        path="code.py",
        name="f",
        qualname="f",
        start_line=1,
        end_line=2,
    )
    site = next(item for item in bench._sites(root, [node], None) if item.operator == "constant")
    line = (root / "code.py").read_bytes().splitlines()[1]
    assert line[site.col_offset : site.end_col_offset] == b"3"
    assert site.mutated == "4"


def test_filtering_precedes_sampling_and_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _fixture(tmp_path)
    pricing = root / "shop" / "pricing.py"
    pricing.write_text(
        pricing.read_text(encoding="utf-8") + "\n\ndef unused():\n    return 42\n", encoding="utf-8"
    )
    original = bench._sites

    def select(root: Path, nodes: list[Node], scope: str | None) -> list[bench.Site]:
        return [
            item
            for item in original(root, nodes, scope)
            if item.id == TAX_SITE or item.node_id.endswith("::unused")
        ]

    monkeypatch.setattr(bench, "_sites", select)
    report = bench.run_benchmark(root, tmp_path / "state", max_mutants=1, seed=0)
    assert [mutant.id for mutant in report.mutants] == [TAX_SITE]
    assert report.uncovered_dropped == 1
    saved = json.loads((report.report_dir / "report.json").read_text(encoding="utf-8"))
    assert saved["include_uncovered"] is False
    assert saved["uncovered_dropped"] == 1
    assert "Uncovered sites dropped: 1" in (report.report_dir / "report.md").read_text(
        encoding="utf-8"
    )


def test_source_comparison_ignores_formatting_but_not_literal_content() -> None:
    from encomm_synapse.bench_diagnosis import _function_source, _source_tokens

    assert _source_tokens("def f():\n    return 1 + 2\n") == _source_tokens(
        "def f( ):\n  return 1+2\n"
    )
    assert _source_tokens('def f():\n    return "a b"\n') != _source_tokens(
        'def f():\n    return "ab"\n'
    )
    original = _function_source("@deco(1)\ndef f():\n    return 1\n", "module.py::f")
    changed = _function_source("@deco(2)\ndef f():\n    return 1\n", "module.py::f")
    assert original is not None and changed is not None
    assert _source_tokens(original) != _source_tokens(changed)
