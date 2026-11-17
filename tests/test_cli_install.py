"""Installation is allowlisted, confirmed and isolated per account."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse import proc
from encomm_synapse.llm import install
from encomm_synapse.runner.adapters import resolve_tool
from encomm_synapse.server.hub import create_hub_app


def _wait(preset: str, state: Path) -> dict[str, object]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = install.progress(preset, state)
        if result and not result.get("running"):
            return result
        time.sleep(0.02)
    raise AssertionError("installation did not finish")


def test_confirmation_permissions_prefix_and_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "npm.py"
    log = tmp_path / "args.json"
    script.write_text(
        "import json, os, pathlib, sys\n"
        "pathlib.Path(os.environ['FAKE_NPM_ARGS']).write_text(json.dumps(sys.argv[1:]))\n"
        "print('a private output line', flush=True)\n"
        "print('EACCES permission denied', flush=True) if '--prefix' not in sys.argv else None\n"
        "sys.exit(0 if '--prefix' in sys.argv else 1)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_NPM_ARGS", str(log))
    monkeypatch.setattr(install, "npm_executable", lambda: [sys.executable, str(script)])
    monkeypatch.setattr(install, "outside_hermes", lambda _path: True)
    monkeypatch.setattr(
        proc,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, b"C:/safe-npm", b""),
    )
    with pytest.raises(ValueError, match="confirmation"):
        install.start("gemini", tmp_path, "npm install anything")
    assert not log.exists()
    command = install.command("gemini", tmp_path)
    assert command == "npm install -g @google/gemini-cli"
    assert install.start("gemini", tmp_path, command)["started"]
    first = _wait("gemini", tmp_path)
    assert first["phase"] == "permission"
    assert "private output" not in str(first)
    assert json.loads(log.read_text()) == ["install", "-g", "@google/gemini-cli"]
    retry = str(first["retry_command"])
    assert install.start("gemini", tmp_path, retry, user_prefix=True)["started"]
    second = _wait("gemini", tmp_path)
    assert second["phase"] == "installed"
    assert json.loads(log.read_text()) == [
        "install",
        "-g",
        "@google/gemini-cli",
        "--prefix",
        str(tmp_path.resolve() / "npm"),
    ]


def test_missing_node_and_unconfirmed_http_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install, "npm_executable", lambda: None)
    command = install.command("qwen", tmp_path)
    assert install.start("qwen", tmp_path, command)["started"] is False
    with TestClient(
        create_hub_app(tmp_path, watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        result = client.get("/api/llm/cli/qwen/install").json()
        assert result["npm_available"] is False
        assert client.post("/api/llm/cli/qwen/install", json={}).status_code == 400
        assert client.post("/api/llm/cli/unknown/install", json={}).status_code == 404
        assert (
            client.post(
                "/api/llm/cli/qwen/install",
                json={"confirmed_command": command},
                headers={"origin": "http://evil.test"},
            ).status_code
            == 403
        )


def test_resolve_official_tool_in_user_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import encomm_synapse.runner.adapters as adapters

    monkeypatch.setattr(shutil, "which", lambda _, **_kwargs: None)
    monkeypatch.setattr(adapters, "outside_hermes", lambda _path: True)
    directory = tmp_path / "npm" / ("" if sys.platform == "win32" else "bin")
    directory.mkdir(parents=True)
    candidate = directory / ("qwen.cmd" if sys.platform == "win32" else "qwen")
    candidate.touch()
    assert resolve_tool("qwen", tmp_path) == [str(candidate)]
    assert resolve_tool("other", tmp_path) is None


def test_install_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "slow.py"
    started = tmp_path / "started"
    script.write_text(
        "import os, pathlib, time\n"
        "pathlib.Path(os.environ['FAKE_NPM_STARTED']).touch()\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_NPM_STARTED", str(started))
    monkeypatch.setattr(install, "npm_executable", lambda: [sys.executable, str(script)])
    monkeypatch.setattr(install, "outside_hermes", lambda _path: True)
    assert install.start(
        "qwen", tmp_path, install.command("qwen", tmp_path, user_prefix=True), user_prefix=True
    )["started"]
    deadline = time.monotonic() + 10
    while not started.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert started.exists()
    assert install.cancel("qwen", tmp_path)["cancelled"]
    assert _wait("qwen", tmp_path)["phase"] == "cancelled"


def test_system_node_precedes_hermes_and_hermes_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = tmp_path / "local"
    hermes = local / "hermes" / "node"
    system = tmp_path / "program-files" / "nodejs"
    hermes.mkdir(parents=True)
    system.mkdir(parents=True)
    name = "node.exe" if sys.platform == "win32" else "node"
    for directory in (hermes, system):
        candidate = directory / name
        candidate.touch()
        candidate.chmod(0o755)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMFILES", str(system.parent))
    monkeypatch.setenv("PATH", str(hermes))
    found = resolve_tool("node")
    assert found is not None
    assert Path(found[0]) == system / name
    (system / name).unlink()
    assert resolve_tool("node", tmp_path / "config") is None
