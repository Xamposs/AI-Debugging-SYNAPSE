"""Official CLI adapters receive their prompts through a private process pipe."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Literal

import pytest

from encomm_synapse import jobs, proc
from encomm_synapse.llm import cli
from encomm_synapse.llm.config import Provider


def test_npm_launcher_uses_node_directly_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = tmp_path / "codex.cmd"
    launcher.touch()
    package_root = tmp_path / "node_modules" / "@openai" / "codex"
    entry = package_root / "bin" / "codex.js"
    entry.parent.mkdir(parents=True)
    entry.touch()
    (package_root / "package.json").write_text(
        json.dumps({"bin": {"codex": "bin/codex.js"}}), encoding="utf-8"
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        shutil, "which", lambda name, **_kwargs: str(launcher) if name == "codex" else "node.exe"
    )
    assert cli.executable("codex") == ["node.exe", str(entry)]


@pytest.mark.parametrize(
    ("preset", "scope", "package", "entry_path"),
    [
        ("gemini", "@google", "gemini-cli", "bundle/gemini.js"),
        ("qwen", "@qwen-code", "qwen-code", "cli-entry.js"),
    ],
)
def test_npm_launcher_reads_current_gemini_and_qwen_bin_entries(
    preset: str,
    scope: str,
    package: str,
    entry_path: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = tmp_path / f"{preset}.cmd"
    launcher.touch()
    package_root = tmp_path / "node_modules" / scope / package
    package_root.mkdir(parents=True)
    entry = package_root / entry_path
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.touch()
    (package_root / "package.json").write_text(
        json.dumps({"bin": {preset: entry_path}}), encoding="utf-8"
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        cli,
        "resolve_tool",
        lambda name: [str(launcher)] if name == preset else ["node.exe"],
    )
    assert cli.executable(preset) == ["node.exe", str(entry.resolve())]


def test_claude_status_exposes_identity_but_not_other_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "executable", lambda _preset: ["claude"])
    monkeypatch.setattr(
        proc,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, b'{"email":"user@example.test","token":"secret"}', b""
        ),
    )
    assert cli.status("claude") == {
        "installed": True,
        "connected": True,
        "identity": "user@example.test",
    }


@pytest.mark.parametrize("preset", ["codex", "claude", "gemini", "qwen"])
def test_prompt_uses_stdin_and_empty_workdir(
    preset: Literal["codex", "claude", "gemini", "qwen"],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "fake.py"
    observed = tmp_path / "observed.json"
    script.write_text(
        "import json, os, pathlib, sys\n"
        "data = {'argv': sys.argv[1:], 'cwd': os.getcwd(), "
        "'files': os.listdir(), 'prompt': sys.stdin.read()}\n"
        "pathlib.Path(os.environ['P9B_OBSERVED']).write_text(json.dumps(data), encoding='utf-8')\n"
        "print(json.dumps({'item': {'type': 'agent_message', 'text': 'done'}}) "
        "if sys.argv[1] == 'exec' else json.dumps({'result': 'done'}))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("P9B_OBSERVED", str(observed))
    monkeypatch.setattr(cli, "executable", lambda _preset: [sys.executable, str(script)])
    provider = Provider(kind="cli", cli=preset, base_url="", model="example")
    state = tmp_path / "state"
    assert cli.complete(provider, "x" * 60000, state, 10) == "done"
    actual = json.loads(observed.read_text(encoding="utf-8"))
    assert (
        actual["prompt"]
        == ("Answer only; do not run tools.\n\n" if preset == "gemini" else "") + "x" * 60000
    )
    assert actual["files"] == []
    assert Path(actual["cwd"]).is_relative_to(state)
    assert "x" * 100 not in " ".join(actual["argv"])
    if preset == "codex":
        assert "read-only" in actual["argv"]
        assert "--skip-git-repo-check" in actual["argv"]
        assert "shell_tool" in actual["argv"]
        assert "view_image" in actual["argv"]
        assert 'web_search="disabled"' in actual["argv"]
    elif preset == "claude":
        assert "--safe-mode" in actual["argv"]
        assert "--tools" in actual["argv"]
        assert actual["argv"][actual["argv"].index("--tools") + 1] == ""
    elif preset == "gemini":
        assert actual["argv"][:2] == ["-p", ""]
        assert actual["argv"][actual["argv"].index("--approval-mode") + 1] == "plan"
        assert "--skip-trust" in actual["argv"]
        assert actual["argv"][actual["argv"].index("-o") + 1] == "json"
    else:
        assert actual["argv"][:2] == ["-p", ""]
        assert actual["argv"][actual["argv"].index("--approval-mode") + 1] == "plan"
        assert "--safe-mode" in actual["argv"]
        assert actual["argv"][actual["argv"].index("--max-tool-calls") + 1] == "0"


def test_missing_unsupported_and_plain_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "executable", lambda _preset: None)
    assert cli.status("codex")["installed"] is False
    provider = Provider(kind="cli", cli="codex", base_url="", model="example")
    with pytest.raises(cli.CliError, match="Install"):
        cli.complete(provider, "hello", tmp_path, 1)
    assert cli._answer("plain answer", "claude") == "plain answer"
    monkeypatch.setattr(cli, "executable", lambda _preset: [sys.executable])


@pytest.mark.parametrize(
    ("preset", "credential_path"),
    [
        ("gemini", Path(".gemini") / "oauth_creds.json"),
        ("qwen", Path(".qwen") / "oauth_creds.json"),
    ],
)
def test_oauth_status_checks_credential_existence_only(
    preset: str,
    credential_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "executable", lambda _preset: ["official-cli"])
    monkeypatch.setattr(Path, "home", lambda *_args: tmp_path)
    assert cli.status(preset) == {"installed": True, "connected": False}
    credential = tmp_path / credential_path
    credential.parent.mkdir(parents=True)
    credential.write_text("not read by SYNAPSE", encoding="utf-8")
    assert cli.status(preset) == {"installed": True, "connected": True}


@pytest.mark.parametrize("preset", ["gemini", "qwen"])
def test_interactive_login_uses_only_explicit_visible_terminal(
    preset: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []
    finished = threading.Event()

    class FakeProcess:
        stdout = None
        returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            finished.set()
            return 0

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(cli, "executable", lambda _preset: ["official-cli"])
    monkeypatch.setattr(cli, "_environment", lambda: {})

    def fake_popen(command: list[str], **options: object) -> FakeProcess:
        calls.append((command, options))
        return FakeProcess()

    monkeypatch.setattr(proc, "popen", fake_popen)
    jobs.reopen(tmp_path)
    assert cli.login(preset, tmp_path)["started"] is True
    assert finished.wait(timeout=3)
    assert calls == [
        (
            ["official-cli"],
            {"long_job": True, "visible": True, "login_terminal": True, "env": {}},
        )
    ]


def test_login_reports_device_code_without_disclosing_other_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "fake_login.py"
    script.write_text(
        "import sys, time\n"
        "if 'status' in sys.argv: sys.exit(1)\n"
        "print('https://auth.openai.com/device', flush=True)\n"
        "print('ABCD-1234', flush=True)\n"
        "print('secret-value-must-not-be-exposed', flush=True)\n"
        "time.sleep(0.5)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "executable", lambda _preset: [sys.executable, str(script)])
    assert cli.login("codex", tmp_path)["started"]
    deadline = time.monotonic() + 5
    progress = cli.login_status("codex")
    while not progress.get("code") and time.monotonic() < deadline:
        time.sleep(0.05)
        progress = cli.login_status("codex")
    assert progress["connected"] is False
    assert progress["url"] == "https://auth.openai.com/device"
    assert progress["code"] == "ABCD-1234"
    assert "secret-value" not in str(progress)


def test_timeout_and_cancel_stop_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "wait.py"
    started = tmp_path / "started"
    script.write_text(
        "import os, pathlib, sys, time\n"
        "sys.stdin.read()\n"
        "pathlib.Path(os.environ['P9B_STARTED']).touch()\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("P9B_STARTED", str(started))
    monkeypatch.setattr(cli, "executable", lambda _preset: [sys.executable, str(script)])
    provider = Provider(kind="cli", cli="codex", base_url="", model="example")
    state = tmp_path / "state"
    with pytest.raises(cli.CliError, match="timed out"):
        cli.complete(provider, "prompt", state, 0.5)
    started.unlink(missing_ok=True)
    failures: list[str] = []

    def run() -> None:
        try:
            cli.complete(provider, "prompt", state, 30)
        except cli.CliError as exc:
            failures.append(str(exc))

    jobs.reopen(state)
    worker = threading.Thread(target=run)
    worker.start()
    deadline = time.monotonic() + 10
    while not started.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert started.exists()
    jobs.cancel(state)
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert failures
