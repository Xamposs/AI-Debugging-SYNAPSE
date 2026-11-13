"""Tests for the command line interface."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from encomm_synapse import cli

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
