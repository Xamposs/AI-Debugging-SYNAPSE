"""Tests for the command line interface."""

from __future__ import annotations

import json
import shutil
import webbrowser
from pathlib import Path

import pytest
import uvicorn

from encomm_synapse import cli, paths
from encomm_synapse.paths import db_path, target_id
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


def test_add_registers_a_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "py_small"
    shutil.copytree(FIXTURES / "py_small", root)
    config = tmp_path / "config"
    monkeypatch.setattr(paths, "default_config_dir", lambda: config)

    assert cli.main(["add", str(root)]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["id"] == target_id(root)
    assert payload["name"] == "py_small"
    assert (config / "projects.json").is_file()


def test_add_missing_folder_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "default_config_dir", lambda: tmp_path / "config")

    assert cli.main(["add", str(tmp_path / "missing")]) == 2
    assert "not a directory" in capsys.readouterr().err


def test_hub_builds_the_app_without_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = object()
    seen: dict[str, object] = {}
    opened: list[str] = []

    def fake_hub(config_dir: Path, **kwargs: object) -> object:
        seen["config"] = config_dir
        seen["shutdown"] = kwargs["request_shutdown"]
        return sentinel

    class FakeServer:
        def __init__(self, config: uvicorn.Config) -> None:
            seen["app"] = config.app
            seen["host"] = config.host
            seen["port"] = config.port
            self.should_exit = False

        def run(self) -> None:
            callback = seen["shutdown"]
            assert callable(callback)
            callback()
            assert self.should_exit

    monkeypatch.setattr(cli, "create_hub_app", fake_hub)
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(paths, "default_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))

    assert cli.main(["hub", "--no-browser", "--port", "9911"]) == 0
    assert seen["config"] == tmp_path / "config"
    assert seen["app"] is sentinel
    assert (seen["host"], seen["port"]) == ("127.0.0.1", 9911)
    assert opened == []

    assert cli.main(["hub", "--port", "9912"]) == 0
    assert opened == ["http://127.0.0.1:9912/"]


def test_doctor_json_reports_missing_grammar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from encomm_synapse import doctor
    from encomm_synapse.cli import main

    root = tmp_path / "repo"
    root.mkdir()
    (root / "sample.py").write_text("pass\n", encoding="utf-8")
    monkeypatch.setattr(doctor, "downloaded_languages", lambda: set())
    code = main(["doctor", str(root), "--state-dir", str(tmp_path / "state"), "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert result["grammars"] == [{"language": "python", "status": "missing"}]
    assert result["state"]["size_bytes"] == 0
    assert set(result["mcp"]) == {"Codex", "Claude Code", "OpenCode"}


def test_doctor_treats_data_and_markup_grammars_as_informational(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from encomm_synapse import doctor

    root = tmp_path / "repo"
    root.mkdir()
    names = ["json", "yaml", "toml", "csv", "markdown", "vimdoc", "diff", "html", "css", "xml"]
    for name in names:
        (root / name).write_text("data", encoding="utf-8")
    monkeypatch.setattr(doctor, "detect_language", lambda path: Path(path).name)
    monkeypatch.setattr(doctor, "downloaded_languages", lambda: set())
    assert cli.main(["doctor", str(root), "--state-dir", str(tmp_path / "state"), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert {item["language"] for item in report["grammars"]} == set(names)
    assert all(item["status"] == "warning" for item in report["grammars"])


def test_doctor_prints_copyable_agent_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from encomm_synapse import doctor

    root = tmp_path / "project with spaces"
    root.mkdir()
    monkeypatch.setattr(doctor, "downloaded_languages", set)
    assert cli.main(["doctor", str(root), "--state-dir", str(tmp_path / "state")]) == 0
    output = capsys.readouterr().out
    assert 'Codex:\n[mcp_servers.synapse]\ncommand = "synapse"\nargs = ' in output
    assert "Claude Code:\nclaude mcp add synapse -- synapse mcp " in output
    assert 'OpenCode:\n{\n  "mcp": {' in output
