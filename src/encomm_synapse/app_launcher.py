"""Background hub lifecycle and app-window launcher."""

from __future__ import annotations

import contextlib
import json
import logging
import logging.handlers
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn

import encomm_synapse
from encomm_synapse import paths
from encomm_synapse.projects import ProjectRegistry
from encomm_synapse.server.hub import create_hub_app


def read_instance(config: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((config / "hub.json").read_text(encoding="utf-8"))
        port, token = int(data["port"]), str(data["token"])
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/instance", headers={"X-Synapse-Token": token}
        )
        with urllib.request.urlopen(request, timeout=1) as response:
            identity = json.load(response)
        if identity.get("app") == "synapse" and identity.get("pid") == data["pid"]:
            return dict(data)
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
        pass
    return None


class _RotatingStream:
    """File-like logging stream that rotates during a long-running hub."""

    encoding = "utf-8"

    def __init__(self, file: Path) -> None:
        self.handler = logging.handlers.RotatingFileHandler(
            file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )

    def write(self, text: str) -> int:
        if text.strip():
            record = logging.LogRecord("hub", logging.INFO, "", 0, text.rstrip(), (), None)
            self.handler.handle(record)
        return len(text)

    def flush(self) -> None:
        self.handler.flush()

    def isatty(self) -> bool:
        return False


def serve(port: int) -> int:
    config = paths.default_config_dir()
    config.mkdir(parents=True, exist_ok=True)
    # The parent captures import-time failures; replace the inherited handles so
    # Windows permits rotation while the server is running.
    sys.stdout.close()
    sys.stderr.close()
    stream = _RotatingStream(config / "hub.log")
    sys.stdout = stream
    sys.stderr = stream
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    while port <= 65535:
        try:
            sock.bind(("127.0.0.1", port))
            break
        except OSError:
            port += 1
    else:
        raise OSError("no free port")
    sock.listen(128)
    actual_port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)
    server = uvicorn.Server(
        uvicorn.Config(
            create_hub_app(
                config,
                instance_token=token,
                request_shutdown=lambda: setattr(server, "should_exit", True),
            ),
            host="127.0.0.1",
            port=actual_port,
        )
    )
    record = {
        "pid": os.getpid(),
        "port": actual_port,
        "token": token,
        "started_at": datetime.now(UTC).isoformat(),
        "version": encomm_synapse.__version__,
    }
    file = config / "hub.json"
    tmp = config / f"hub.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(record), encoding="utf-8")
    os.replace(tmp, file)
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()
        with contextlib.suppress(OSError, ValueError):
            if json.loads(file.read_text(encoding="utf-8"))["token"] == token:
                file.unlink()
    return 0


def _rotate(config: Path) -> None:
    log = config / "hub.log"
    if log.exists() and log.stat().st_size >= 5 * 1024 * 1024:
        for index in (3, 2, 1):
            src = log if index == 1 else config / f"hub.log.{index - 1}"
            if src.exists():
                os.replace(src, config / f"hub.log.{index}")


def _focus_window(config: Path) -> bool:
    """Restore a visible window belonging to this dedicated browser profile."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    env = os.environ.copy()
    env["SYNAPSE_APP_PROFILE"] = str(config / "app-profile")
    script = (
        "$p=[Environment]::GetEnvironmentVariable('SYNAPSE_APP_PROFILE');"
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.Name -in @('msedge.exe','chrome.exe') -and "
        "$_.CommandLine -like '*--app=*' -and $_.CommandLine.Contains($p) "
        "} | ForEach-Object { $_.ProcessId }"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        browser_pids = {int(line) for line in result.stdout.splitlines() if line.strip().isdigit()}
    except (OSError, subprocess.SubprocessError):
        return False
    if not browser_pids:
        return False

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found: list[int] = []

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

    def visit(hwnd: int, _param: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        process_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        if process_id.value not in browser_pids:
            return True
        title = ctypes.create_unicode_buffer(512)
        classname = ctypes.create_unicode_buffer(128)
        user32.GetWindowTextW(hwnd, title, len(title))
        user32.GetClassNameW(hwnd, classname, len(classname))
        if "SYNAPSE" in title.value and classname.value == "Chrome_WidgetWin_1":
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(callback_type(visit), 0)
    if not found:
        return False
    user32.ShowWindow(found[0], 9)
    user32.SetForegroundWindow(found[0])
    return True


def open_window(url: str, browser: str, config: Path) -> None:
    names = [browser] if browser != "default" else ["edge", "chrome"]
    for name in names:
        exe = "msedge.exe" if name == "edge" else "chrome.exe"
        candidates = [shutil.which(exe)]
        for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            if os.environ.get(var):
                vendor = "Microsoft/Edge" if name == "edge" else "Google/Chrome"
                candidates.append(str(Path(os.environ[var]) / vendor / "Application" / exe))
        for candidate in candidates:
            if candidate and Path(candidate).is_file():
                subprocess.Popen(
                    [candidate, f"--app={url}", f"--user-data-dir={config / 'app-profile'}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
    webbrowser.open(url)


@contextlib.contextmanager
def _launch_lock(config: Path) -> Iterator[None]:
    """Serialize discovery and startup with a crash-released SQLite transaction."""
    with contextlib.closing(sqlite3.connect(config / "hub-lock.db", timeout=20)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            connection.rollback()


def launch(port: int, no_window: bool, browser: str) -> int:
    config = paths.default_config_dir()
    config.mkdir(parents=True, exist_ok=True)
    with _launch_lock(config):
        return _launch_locked(port, no_window, browser, config)


def _launch_locked(port: int, no_window: bool, browser: str, config: Path) -> int:
    instance = read_instance(config)
    reused = instance is not None
    if instance is None:
        _rotate(config)
        interpreter = Path(sys.executable)
        pythonw = interpreter.with_name("pythonw.exe")
        if sys.platform == "win32" and pythonw.is_file():
            interpreter = pythonw
        flags = 0
        if sys.platform == "win32":
            flags = (
                subprocess.CREATE_NO_WINDOW
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        with (config / "hub.log").open("ab") as log:
            subprocess.Popen(
                [str(interpreter), "-m", "encomm_synapse", "_app-server", "--port", str(port)],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                creationflags=flags,
                start_new_session=sys.platform != "win32",
            )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            instance = read_instance(config)
            if instance is not None:
                break
            time.sleep(0.1)
        if instance is None:
            print(f"error: hub did not start; see {config / 'hub.log'}", file=sys.stderr)
            return 1
    url = f"http://127.0.0.1:{instance['port']}/"
    if not no_window and not (reused and _focus_window(config)):
        open_window(url, browser, config)
    return 0


def stop() -> int:
    config = paths.default_config_dir()
    config.mkdir(parents=True, exist_ok=True)
    with _launch_lock(config):
        return _stop_locked(config)


def _stop_locked(config: Path) -> int:
    instance = read_instance(config)
    if instance is None:
        (config / "hub.json").unlink(missing_ok=True)
        print("not running")
        return 0
    pid = int(instance["pid"])
    handle = None
    kernel = None
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = kernel.OpenProcess(0x00100001, False, pid)
        if not handle or read_instance(config) != instance:
            if handle:
                kernel.CloseHandle(handle)
            print("error: cannot verify hub process", file=sys.stderr)
            return 1
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{instance['port']}/api/shutdown",
            method="POST",
            headers={"X-Synapse-Token": instance["token"]},
        )
        with (
            contextlib.suppress(OSError, urllib.error.URLError),
            urllib.request.urlopen(request, timeout=3),
        ):
            pass
        file = config / "hub.json"
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and file.exists():
            time.sleep(0.1)
        if file.exists():
            if kernel is not None and handle:
                if not kernel.TerminateProcess(handle, 1):
                    print("error: could not stop hub process", file=sys.stderr)
                    return 1
                if kernel.WaitForSingleObject(handle, 5000) != 0:
                    print("error: hub process did not exit", file=sys.stderr)
                    return 1
            elif read_instance(config) == instance:
                os.kill(pid, signal.SIGTERM)
            else:
                print("error: cannot safely verify hub process", file=sys.stderr)
                return 1
            file.unlink(missing_ok=True)
        print("stopped")
        return 0
    finally:
        if kernel is not None and handle:
            kernel.CloseHandle(handle)


def status() -> int:
    config = paths.default_config_dir()
    instance = read_instance(config)
    if instance is None:
        print("not running")
        return 0
    started = datetime.fromisoformat(instance["started_at"])
    uptime = datetime.now(UTC) - started
    print(
        f"running: http://127.0.0.1:{instance['port']}/\npid: {instance['pid']}\n"
        f"uptime: {uptime}\nprojects: {len(ProjectRegistry(config).list())}"
    )
    return 0
