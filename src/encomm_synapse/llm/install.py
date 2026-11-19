"""Explicit, allowlisted installation of official subscription CLIs."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from encomm_synapse import jobs, proc
from encomm_synapse.runner.adapters import independent_node_path, outside_hermes, resolve_tool
from encomm_synapse.runner.run import _kill_tree

PACKAGES = {
    "codex": "@openai/codex",
    "claude": "@anthropic-ai/claude-code",
    "gemini": "@google/gemini-cli",
    "qwen": "@qwen-code/qwen-code",
}
_lock = threading.Lock()
_records: dict[tuple[Path, str], dict[str, Any]] = {}
_processes: dict[tuple[Path, str], subprocess.Popen[Any]] = {}


def command(preset: str, config_dir: Path, *, user_prefix: bool = False) -> str:
    """Describe exactly the npm arguments requiring explicit confirmation."""
    args = ["npm", "install", "-g", PACKAGES[preset]]
    if user_prefix:
        args.extend(["--prefix", str(config_dir.resolve() / "npm")])
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


def npm_executable() -> list[str] | None:
    """Resolve npm without invoking a Windows shell shim."""
    npm = resolve_tool("npm")
    node = resolve_tool("node")
    if not npm or not node:
        return None
    path = Path(npm[0])
    if sys.platform == "win32" and path.suffix.lower() in {".cmd", ".bat"}:
        entry = path.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
        if not entry.is_file():
            return None
        return [node[0], str(entry)]
    return npm


def progress(preset: str, config_dir: Path) -> dict[str, Any]:
    """Return safe installation progress, never raw npm output."""
    key = (config_dir.resolve(), preset)
    with _lock:
        return dict(_records.get(key, {}))


def start(
    preset: str, config_dir: Path, confirmed: str, *, user_prefix: bool = False
) -> dict[str, Any]:
    """Start only the exact allowlisted command explicitly confirmed by the caller."""
    expected = command(preset, config_dir, user_prefix=user_prefix)
    if confirmed != expected:
        raise ValueError("confirmation does not match the install command")
    executable = npm_executable()
    if executable is None:
        return {"started": False, "message": "Install Node.js LTS from nodejs.org"}
    if user_prefix:
        if not outside_hermes(str(config_dir.resolve() / "npm")):
            raise ValueError("the install prefix must be outside Hermes")
    else:
        try:
            env = dict(os.environ)
            env["PATH"] = independent_node_path()
            result = proc.run(
                [*executable, "config", "get", "prefix"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
                env=env,
            )
            prefix = result.stdout.decode("utf-8", "replace").strip()
            if result.returncode or not prefix or not outside_hermes(prefix):
                raise ValueError("the global prefix is unavailable or inside Hermes")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("could not safely check the global prefix") from exc
    key = (config_dir.resolve(), preset)
    with _lock:
        existing = _records.get(key)
        if existing and existing.get("running"):
            return dict(existing)
        record: dict[str, Any] = {
            "started": True,
            "running": True,
            "phase": "installing",
            "output_lines": 0,
            "command": expected,
        }
        _records[key] = record

    def work() -> None:
        args = [*executable, "install", "-g", PACKAGES[preset]]
        if user_prefix:
            args.extend(["--prefix", str(config_dir.resolve() / "npm")])
        process: subprocess.Popen[Any] | None = None
        permission = False
        try:
            env = dict(os.environ)
            env["PATH"] = independent_node_path()
            process = proc.popen(
                args, long_job=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env
            )
            with _lock:
                _processes[key] = process
                cancelled = bool(record.get("cancelled"))
            jobs.register(process, config_dir)
            if cancelled:
                _kill_tree(process)

            def read() -> None:
                nonlocal permission
                assert process is not None and process.stdout is not None
                for line in iter(process.stdout.readline, b""):
                    text = line.decode("utf-8", "replace").lower()
                    if any(item in text for item in ("eacces", "eperm", "permission denied")):
                        permission = True
                    with _lock:
                        record["output_lines"] += 1

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            try:
                process.wait(timeout=600)
            except subprocess.TimeoutExpired:
                _kill_tree(process)
                process.wait()
                with _lock:
                    record["timed_out"] = True
            reader.join(timeout=2)
            with _lock:
                record["exit_code"] = process.returncode
                if record.get("cancelled"):
                    record["phase"] = "cancelled"
                elif record.get("timed_out"):
                    record["phase"] = "timeout"
                elif process.returncode == 0:
                    record["phase"] = "installed"
                elif permission and not user_prefix:
                    record["phase"] = "permission"
                    record["retry_command"] = command(preset, config_dir, user_prefix=True)
                else:
                    record["phase"] = "failed"
        except OSError:
            with _lock:
                record["phase"] = "failed"
                record["message"] = "Could not start npm."
        finally:
            if process is not None:
                jobs.unregister(process)
            with _lock:
                _processes.pop(key, None)
                record["running"] = False

    threading.Thread(target=work, name=f"synapse-install-{preset}", daemon=True).start()
    return dict(record)


def cancel(preset: str, config_dir: Path) -> dict[str, Any]:
    """Cancel this install only, not other project jobs."""
    key = (config_dir.resolve(), preset)
    with _lock:
        record = _records.get(key)
        if not record or not record.get("running"):
            return {"cancelled": False}
        record["cancelled"] = True
        process = _processes.get(key)
    if process is not None:
        _kill_tree(process)
    return {"cancelled": True}


def managed(preset: str, config_dir: Path) -> bool:
    """True when SYNAPSE installed this CLI (it lives in the SYNAPSE npm prefix)."""
    found = resolve_tool(preset, config_dir)
    if not found:
        return False
    try:
        return Path(found[0]).resolve().is_relative_to((config_dir / "npm").resolve())
    except OSError:
        return False


def latest_version(preset: str) -> str | None:
    """Ask npm for the newest published version of the official package (user action)."""
    executable = npm_executable()
    if executable is None:
        return None
    try:
        result = proc.run(
            [*executable, "view", PACKAGES[preset], "version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "PATH": independent_node_path()},
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (
        result.stdout.decode("utf-8", errors="replace")
        if isinstance(result.stdout, bytes)
        else str(result.stdout)
    ).strip()
    return text.splitlines()[-1].strip() if result.returncode == 0 and text else None


UPDATE_HINTS = {
    "codex": (
        "This Codex CLI was installed outside SYNAPSE (for example by the Codex app). "
        "SYNAPSE can install its own current copy; your sign-in stays the same."
    ),
    "claude": "Run: claude update",
    "gemini": "Run: npm install -g @google/gemini-cli",
    "qwen": "Run: npm install -g @qwen-code/qwen-code",
}
