"""Tests for the command line interface."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from encomm_synapse import cli
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def test_index_command_writes_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_small", root)
    state = tmp_path / "state"

    assert cli.main(["index", str(root), "--state-dir", str(state)]) == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["nodes"] == 12
    assert captured.err.startswith("state: ")


def test_index_missing_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["index", str(tmp_path / "missing")]) == 2
    assert "not a directory" in capsys.readouterr().err


def test_grammars_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["grammars", "list"]) == 0
    languages = capsys.readouterr().out.splitlines()
    assert "python" in languages


def test_watch_indexes_to_stderr_and_prints_no_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_small", root)
    state = tmp_path / "state"
    calls: list[str] = []

    class FakeLiveIndexer:
        def __init__(self, root: Path, state_dir: Path, on_changes: object = None) -> None:
            self.on_changes = on_changes

        def start(self) -> None:
            calls.append("start")
            raise KeyboardInterrupt

        def stop(self) -> None:
            calls.append("stop")

    monkeypatch.setattr(cli, "LiveIndexer", FakeLiveIndexer)

    assert cli.main(["watch", str(root), "--state-dir", str(state)]) == 0

    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err.splitlines()[0])["nodes"] == 12
    assert calls == ["start", "stop"]
    with Store(db_path(state)) as store:
        assert [event.type for event in store.events_since(0)] == ["graph.indexed"]
