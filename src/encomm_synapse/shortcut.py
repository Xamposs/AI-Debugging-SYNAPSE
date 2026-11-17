"""Install and remove Windows shell shortcuts."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from encomm_synapse import proc
from encomm_synapse.server.app import WEB_DIR


def shortcut_paths() -> list[Path]:
    appdata = Path(os.environ["APPDATA"])
    programs = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    return [
        Path(os.environ["USERPROFILE"]) / "Desktop" / "SYNAPSE.lnk",
        programs / "SYNAPSE.lnk",
        programs / "Startup" / "SYNAPSE.lnk",
    ]


def _ps(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def install(autostart: bool) -> int:
    if sys.platform != "win32":
        print("Create a desktop launcher that runs: synapse app")
        return 0
    executable = Path(sys.argv[0]).resolve()
    if not executable.is_file():
        found = shutil.which("synapse")
        if not found:
            print("error: cannot locate synapse executable", file=sys.stderr)
            return 1
        executable = Path(found).resolve()
    targets = shortcut_paths()
    if not autostart:
        targets = targets[:2]
    for index, target in enumerate(targets):
        target.parent.mkdir(parents=True, exist_ok=True)
        arguments = "app --no-window" if index == 2 else "app"
        script = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(" + _ps(str(target)) + ");"
            "$s.TargetPath=" + _ps(str(executable)) + ";"
            "$s.Arguments=" + _ps(arguments) + ";"
            "$s.WorkingDirectory=" + _ps(str(Path.home())) + ";"
            "$s.IconLocation=" + _ps(str(WEB_DIR / "synapse.ico")) + ";"
            "$s.WindowStyle=7;$s.Save()"
        )
        proc.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], check=True
        )
        print(f"installed: {target}")
    return 0


def remove() -> int:
    if sys.platform != "win32":
        print("Remove the desktop launcher you created for synapse app.")
        return 0
    for target in shortcut_paths():
        target.unlink(missing_ok=True)
        print(f"removed: {target}")
    return 0
