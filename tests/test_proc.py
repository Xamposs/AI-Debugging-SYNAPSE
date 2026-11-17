"""Subprocess creation uses one console and stdin policy."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from encomm_synapse import proc


def test_all_subprocess_calls_use_helper() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "encomm_synapse"
    offenders = []
    for path in source.rglob("*.py"):
        if path.name == "proc.py":
            continue
        text = path.read_text(encoding="utf-8")
        if "subprocess.Popen(" in text or "subprocess.run(" in text:
            offenders.append(path.relative_to(source).as_posix())
    assert offenders == []


def test_child_options_hide_console_and_close_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_run(command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(options)
        return subprocess.CompletedProcess(command, 0, b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    proc.run(["tool"], long_job=True)
    assert calls[0]["stdin"] == subprocess.DEVNULL
    if sys.platform == "win32":
        assert calls[0]["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert calls[0]["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert calls[0]["start_new_session"] is True
    with pytest.raises(ValueError):
        proc.run(["tool"], input=b"not permitted")
    with pytest.raises(ValueError):
        proc.popen(["tool"], stdin=subprocess.PIPE)


def test_visible_browser_launch_does_not_add_no_window(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_popen(command: list[str], **options: Any) -> Any:
        calls.append(options)
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    proc.popen(["browser"], visible=True)
    assert calls[0]["stdin"] == subprocess.DEVNULL
    if sys.platform == "win32":
        assert not calls[0].get("creationflags", 0) & subprocess.CREATE_NO_WINDOW


def test_login_terminal_is_only_available_for_explicit_visible_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_popen(command: list[str], **options: Any) -> Any:
        calls.append(options)
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    with pytest.raises(ValueError):
        proc.popen(["tool"], login_terminal=True)
    if sys.platform == "win32":
        proc.popen(["tool"], visible=True, login_terminal=True)
        assert calls[0]["stdin"] is None
        assert calls[0]["creationflags"] & subprocess.CREATE_NEW_CONSOLE
        assert not calls[0]["creationflags"] & subprocess.CREATE_NO_WINDOW
    else:
        with pytest.raises(ValueError):
            proc.popen(["tool"], visible=True, login_terminal=True)


def test_benchmark_applies_patch_without_stdin(tmp_path: Path) -> None:
    from encomm_synapse.bench_diagnosis import _restores_original

    root = tmp_path / "root"
    root.mkdir()
    (root / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8", newline="\n")
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 2\n"
    scratch = tmp_path / "state" / "scratch"
    scratch.parent.mkdir()
    assert _restores_original(
        root, scratch, patch, "app.py", "app.py::f", b"def f():\n    return 2\n"
    )
    assert not scratch.exists()


def test_windows_flags_work_when_constants_are_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CREATE_NEW_CONSOLE", "CREATE_NO_WINDOW", "CREATE_NEW_PROCESS_GROUP"):
        monkeypatch.delattr(subprocess, name, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    options = proc._options({}, long_job=True, visible=False)
    assert options["creationflags"] == 0x08000200
    login = proc._options({}, long_job=False, visible=True, login_terminal=True)
    assert login["creationflags"] == 0x10
