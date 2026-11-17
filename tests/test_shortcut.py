"""Windows shortcut command construction and removal."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from encomm_synapse import shortcut
from encomm_synapse.server.app import WEB_DIR


def test_install_and_remove(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user = tmp_path / "user"
    appdata = tmp_path / "roaming"
    executable = tmp_path / "synapse.exe"
    executable.write_text("", encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", [str(executable)])
    calls: list[list[str]] = []

    def run(argv: list[str], *, check: bool, **options: Any) -> Any:
        assert check
        assert options["stdin"] == subprocess.DEVNULL
        if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            assert options["creationflags"] & subprocess.CREATE_NO_WINDOW
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert shortcut.install(True) == 0
    programs = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    targets = [
        user / "Desktop" / "SYNAPSE.lnk",
        programs / "SYNAPSE.lnk",
        programs / "Startup" / "SYNAPSE.lnk",
    ]
    for i, target in enumerate(targets):

        def quote(value: str) -> str:
            return "'" + value.replace("'", "''") + "'"

        expected = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(" + quote(str(target)) + ");"
            "$s.TargetPath=" + quote(str(executable.resolve())) + ";"
            "$s.Arguments=" + quote("app --no-window" if i == 2 else "app") + ";"
            "$s.WorkingDirectory=" + quote(str(Path.home())) + ";"
            "$s.IconLocation=" + quote(str(WEB_DIR / "synapse.ico")) + ";"
            "$s.WindowStyle=7;$s.Save()"
        )
        assert calls[i] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", expected]
        target.write_text("link", encoding="utf-8")
    assert shortcut.remove() == 0
    assert all(not target.exists() for target in targets)
