"""Reproduction tests are validated and run only inside verification copies."""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from encomm_synapse.diagnosis.verify import _prepare_js_dependencies, verify_patch
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.runner import adapters
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.runner.run import TestRunner


@pytest.fixture
def project(tmp_path: Path) -> tuple[Path, Path, str, str]:
    root, state = tmp_path / "repo", tmp_path / "state"
    shutil.copytree(Path(__file__).parent / "fixtures" / "py_failing", root)
    Indexer(root, state).index()
    save_config(state, TestConfig(rerun_failed=0))
    TestRunner(root, state).run()
    source = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = source.replace('raise ValueError(f"negative value: {value}")', "return value")
    return root, state, source, fixed


def _verify(
    root: Path, state: Path, old: str, new: str, repro: dict[str, str], **kwargs: Any
) -> dict[str, Any]:
    directory = state / "diagnosis" / "repro-test"
    directory.mkdir(parents=True, exist_ok=True)
    return verify_patch(
        root,
        state,
        directory,
        "a",
        0,
        "",
        timeout=90,
        edits=[{"path": "calc/core.py", "old": old, "new": new}],
        repro_test=repro,
        **kwargs,
    )


def test_reproduction_fails_before_and_passes_after(project: tuple[Path, Path, str, str]) -> None:
    root, state, old, fixed = project
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = _verify(
        root,
        state,
        old,
        fixed,
        {
            "path": "tests/test_repro.py",
            "content": "from calc.api import total\n\ndef test_negative():\n"
            "    assert total([1, -2]) == -1\n",
        },
        failure_ids=set(),
    )
    assert result["verdict"] == "fixed_with_repro", result
    assert "tests/test_calc.py::test_total_rejects_negative_values" in result["tests"]
    assert {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    assert not (state / "work" / "a" / "tests" / "test_repro.py").exists()


def test_reproduction_that_already_passes_is_not_proof(
    project: tuple[Path, Path, str, str],
) -> None:
    root, state, old, fixed = project
    result = _verify(
        root,
        state,
        old,
        fixed,
        {
            "path": "tests/test_repro.py",
            "content": "def test_passes():\n    assert True\n",
        },
    )
    assert result["verdict"] == "repro_not_failing"
    assert not (root / "tests/test_repro.py").exists()


def test_reproduction_cannot_overwrite_an_existing_test(
    project: tuple[Path, Path, str, str],
) -> None:
    root, state, old, fixed = project
    existing = root / "tests/test_calc.py"
    original = existing.read_bytes()
    result = _verify(root, state, old, fixed, {"path": "tests/test_calc.py", "content": "bad"})
    assert result["verdict"] == "rejected_repro_test"
    assert existing.read_bytes() == original


def test_unsupported_reproduction_adapter_is_reported(project: tuple[Path, Path, str, str]) -> None:
    root, state, old, fixed = project
    result = _verify(
        root, state, old, fixed, {"path": "tests/repro_test.go", "content": "package tests\n"}
    )
    assert result["verdict"] == "repro_unsupported"
    assert not (root / "tests/repro_test.go").exists()


def test_runtime_problem_can_be_proven_by_reproduction(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "calc").mkdir()
    source = "def fail():\n    return 0\n"
    (root / "calc/core.py").write_text(source, encoding="utf-8")
    (root / "tests/test_other.py").write_text(
        "def test_other():\n    assert True\n", encoding="utf-8"
    )
    Indexer(root, state).index()
    result = _verify(
        root,
        state,
        source,
        source.replace("return 0", "return 1"),
        {
            "path": "tests/test_repro.py",
            "content": "from calc.core import fail\n\ndef test_runtime():\n"
            "    assert fail() == 1\n",
        },
        runtime_root="calc/core.py::fail",
    )
    assert result["verdict"] == "fixed_with_repro", result
    assert (root / "calc/core.py").read_text(encoding="utf-8") == source
    assert not (root / "tests/test_repro.py").exists()


def test_reproduction_can_use_tests_directory_when_none_exists(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "calc").mkdir(parents=True)
    source = "def fail():\n    return 0\n"
    (root / "calc/core.py").write_text(source, encoding="utf-8")
    Indexer(root, state).index()
    result = _verify(
        root,
        state,
        source,
        source.replace("return 0", "return 1"),
        {
            "path": "tests/test_repro.py",
            "content": "from calc.core import fail\n\ndef test_it():\n    assert fail() == 1\n",
        },
        runtime_root="calc/core.py::fail",
    )
    assert result["verdict"] == "fixed_with_repro", result
    assert not (root / "tests").exists()


def test_runtime_diagnosis_reports_verified_with_reproduction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.diagnosis import consensus
    from encomm_synapse.live.runtime import record
    from encomm_synapse.llm.config import LlmConfig, Provider, Roles
    from encomm_synapse.problems import problems

    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    source = "def broken():\n    return 0\n"
    code = root / "app.py"
    code.write_text(source, encoding="utf-8")
    Indexer(root, state).index()
    record(
        root,
        state,
        {
            "type": "ValueError",
            "message": "bad",
            "before": [],
            "after": [],
            "lines": [f'  File "{code}", line 2, in broken', "ValueError: bad"],
        },
    )
    problem = next(item for item in problems(state, root) if item["kind"] == "runtime")
    repro = {
        "path": "tests/test_repro.py",
        "content": "from app import broken\n\ndef test_broken():\n    assert broken() == 1\n",
    }
    model_answer = json.dumps(
        {
            "root_cause_node": "app.py::broken",
            "explanation": "wrong value",
            "confidence": 1,
            "edits": [
                {"path": "app.py", "old": source, "new": source.replace("return 0", "return 1")}
            ],
            "repro_test": repro,
        }
    )
    monkeypatch.setattr(consensus, "complete", lambda *_args, **_kwargs: model_answer)
    config = LlmConfig(
        providers={"fake": Provider(kind="openai", base_url="http://127.0.0.1:1", model="fake")},
        roles=Roles(a="fake"),
        timeout_s=60,
    )
    result = consensus.diagnose(root, state, config, mode="single", problem_id=problem["id"])
    assert result["status"] == "verified"
    assert result["repro_test"] == repro
    assert result["answers"][0]["verdict"] == "fixed_with_repro"
    assert code.read_text(encoding="utf-8") == source
    assert not (root / repro["path"]).exists()


@pytest.mark.parametrize("name", ["../outside/test_bad.py", "tests/random.py", "C:/test_bad.py"])
def test_reproduction_rejects_unsafe_or_invalid_names(
    project: tuple[Path, Path, str, str], name: str
) -> None:
    root, state, old, fixed = project
    assert (
        _verify(root, state, old, fixed, {"path": name, "content": "pass\n"})["verdict"]
        == "rejected_repro_test"
    )


@pytest.mark.parametrize("name", ["vitest", "jest"])
def test_javascript_reproduction_uses_single_file_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    (root / "tests").mkdir(parents=True)
    (root / "calc").mkdir()
    (root / "node_modules").mkdir()
    (root / "node_modules/marker.txt").write_text("target dependency", encoding="utf-8")
    original = "export function f() { return 0; }\n"
    (root / "calc/core.py").write_text(original, encoding="utf-8")
    fake = tmp_path / "fake_vitest.py"
    fake.write_text(
        "from pathlib import Path\nimport sys\n"
        "assert sys.argv[-1] == 'tests/repro.test.js'\n"
        "marker = Path('node_modules/marker.txt')\n"
        "assert marker.is_file()\n"
        "marker.write_text('work copy only')\n"
        "bad = 'return 0' in Path('calc/core.py').read_text()\n"
        "failure = '<failure message=\"failed\">failed</failure>' if bad else ''\n"
        'head = \'<testsuite><testcase classname="tests/repro.test.js" name="repro">\'\n'
        "Path(sys.argv[1]).write_text(head + failure + '</testcase></testsuite>')\n",
        encoding="utf-8",
    )
    adapter = adapters.Adapter(
        name, (sys.executable, str(fake), "{junit}"), sys.executable, supports_selection=True
    )
    monkeypatch.setattr(adapters, "detect_adapters", lambda *_args, **_kwargs: [adapter])
    monkeypatch.setattr(
        "encomm_synapse.runner.run.detect_adapters", lambda *_args, **_kwargs: [adapter]
    )
    Indexer(root, state).index()
    result = _verify(
        root,
        state,
        original,
        original.replace("return 0", "return 1"),
        {
            "path": "tests/repro.test.js",
            "content": "test('repro', () => expect(f()).toBe(1));\n",
        },
        runtime_root="calc/core.py::f",
    )
    assert result["verdict"] == "fixed_with_repro", result
    assert not (root / "tests/repro.test.js").exists()
    assert (root / "node_modules/marker.txt").read_text(encoding="utf-8") == "target dependency"


def test_javascript_dependency_copy_rejects_secrets_and_external_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, work = tmp_path / "repo", tmp_path / "work"
    (root / "node_modules").mkdir(parents=True)
    work.mkdir()
    dependency = root / "node_modules/unsafe"
    dependency.write_text("a confidential-token value", encoding="utf-8")
    with pytest.raises(ValueError, match="configured credentials"):
        _prepare_js_dependencies(root, work, ("confidential-token",), time.monotonic() + 10)
    assert all(
        b"confidential-token" not in item.read_bytes() for item in work.rglob("*") if item.is_file()
    )
    dependency.write_text("harmless", encoding="utf-8")
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path, "is_symlink", lambda item: item == dependency or original_is_symlink(item)
    )
    monkeypatch.setattr(
        "encomm_synapse.diagnosis.verify.os.readlink", lambda _item: str(tmp_path / "outside")
    )
    with pytest.raises(ValueError, match="dependency link"):
        _prepare_js_dependencies(root, work, (), time.monotonic() + 10)
