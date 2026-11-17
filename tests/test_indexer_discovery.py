"""Tests for indexer discovery, skipping and missing grammars."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from encomm_synapse.graph import languages
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def _copy_fixture(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_small", root)
    return root


def _node_ids(state: Path) -> set[str]:
    with Store(db_path(state)) as store:
        return {node.id for node in store.nodes()}


def test_git_discovery_respects_gitignore(tmp_path: Path) -> None:
    root = _copy_fixture(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    (root / ".gitignore").write_bytes(b"ignored/\n")
    ignored = root / "ignored"
    ignored.mkdir()
    (ignored / "x.py").write_bytes(b"def hidden() -> int:\n    return 1\n")

    state = tmp_path / "state"
    summary = Indexer(root, state).index()

    ids = _node_ids(state)
    assert not [node_id for node_id in ids if node_id.startswith("ignored/")]
    assert "pkg/store.py::Store" in ids
    assert summary.files == 4
    assert summary.missing_grammars == []


def test_skips_unknown_language_and_oversized_file(tmp_path: Path) -> None:
    root = _copy_fixture(tmp_path)
    (root / "notes.unknownext").write_bytes(b"not a known language\n")
    (root / "big.py").write_bytes(b"x = 1\n" * 200_000)

    state = tmp_path / "state"
    summary = Indexer(root, state).index()

    assert summary.skipped_files == 2
    assert summary.files == 4
    ids = _node_ids(state)
    assert "notes.unknownext" not in ids
    assert "big.py" not in ids
    assert not [node_id for node_id in ids if node_id.startswith("big.py")]


def test_size_limit_is_checked_before_the_language_cache(tmp_path: Path) -> None:
    root = _copy_fixture(tmp_path)
    (root / "zzz_big.py").write_bytes(b"def huge() -> int:\n    return 1\n" + b"x = 1\n" * 200_000)

    state = tmp_path / "state"
    summary = Indexer(root, state).index()

    assert summary.skipped_files == 1
    assert summary.files == 4
    ids = _node_ids(state)
    assert not [node_id for node_id in ids if node_id.startswith("zzz_big.py")]


def test_missing_grammar_is_reported_and_never_downloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _copy_fixture(tmp_path)

    def available_languages() -> set[str]:
        return {"javascript"}

    monkeypatch.setattr(languages, "downloaded_languages", available_languages)

    state = tmp_path / "state"
    summary = Indexer(root, state).index()

    assert summary.missing_grammars == ["python"]
    with Store(db_path(state)) as store:
        event = store.latest_event("graph.indexed")
    assert event is not None
    assert event.payload["missing_grammars"] == [{"language": "python", "files": 4}]
    assert summary.files == 0
    assert summary.nodes == 0
    assert summary.skipped_files == 4
    assert _node_ids(state) == set()


def test_data_files_do_not_create_missing_grammar_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "config.json").write_text('{"key": "value"}', encoding="utf-8")
    (root / "module.py").write_text("def f(): pass\n", encoding="utf-8")
    monkeypatch.setattr(languages, "downloaded_languages", lambda: set())
    state = tmp_path / "state"
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        event = store.latest_event("graph.indexed")
    assert event is not None
    assert event.payload["missing_grammars"] == [{"language": "python", "files": 1}]
