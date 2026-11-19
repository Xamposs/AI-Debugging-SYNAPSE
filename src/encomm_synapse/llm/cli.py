"""Run a subscription provider's official command-line client.

The provider owns authentication. Prompts are sent over a private pipe, never argv.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from encomm_synapse import jobs, proc
from encomm_synapse.llm.config import Provider
from encomm_synapse.runner.adapters import independent_node_path, resolve_tool
from encomm_synapse.runner.run import _kill_tree

INSTALL = {
    "codex": "npm i -g @openai/codex",
    "claude": "npm i -g @anthropic-ai/claude-code",
    "gemini": "npm i -g @google/gemini-cli",
    "qwen": "npm i -g @qwen-code/qwen-code",
}
MODELS = {
    "codex": [
        "gpt-5.6-terra",
        "gpt-5.6-sol",
        "gpt-6-astra",
        "gpt-5.6-luna",
        "gpt-daybreak-blue-latest",
        "gpt-daybreak-red-latest",
        "gpt-5.5",
        "gpt-5.4",
        "gpt-5.4-mini",
        "gpt-5.2",
        "codex-auto-review",
    ],
    "claude": ["sonnet", "opus", "haiku"],
    "gemini": ["gemini-3.5-flash", "gemini-2.5-pro", "gemini-3.1-flash-lite", "auto"],
    "qwen": ["qwen3-coder-plus", "qwen3-coder-flash"],
}

_login_lock = threading.Lock()
_logins: dict[str, dict[str, Any]] = {}
_INTERACTIVE_LOGINS = ("claude", "gemini", "qwen")


class CliError(RuntimeError):
    """The official client could not be run safely or return an answer."""


def _environment() -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = independent_node_path()
    return env


def models(preset: str) -> list[str]:
    """Use a local CLI catalog when available, otherwise curated defaults."""
    command = executable(preset)
    if preset == "codex" and command:
        # The live catalog first (what the account can use today), the catalog bundled in
        # the installed CLI only as a fallback: an old CLI bundles an old list.
        for arguments in (["debug", "models"], ["debug", "models", "--bundled"]):
            try:
                result = proc.run(
                    command + arguments,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=_environment(),
                    timeout=20,
                )
                names = codex_catalog(json.loads(result.stdout))
                if result.returncode == 0 and names:
                    return names
            except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
                continue
    if preset == "gemini" and command:
        try:
            result = proc.run(
                command + ["--list-models"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_environment(),
                timeout=10,
            )
            output = (
                result.stdout.decode("utf-8", errors="replace")
                if isinstance(result.stdout, bytes)
                else result.stdout
            )
            names = list(dict.fromkeys(re.findall(r"\b(?:auto|gemini-[A-Za-z0-9.-]+)\b", output)))
            if result.returncode == 0 and names:
                return names
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            pass
    return list(MODELS[preset])


def codex_catalog(data: object) -> list[str]:
    """Model ids Codex itself offers in its picker, in Codex's own order.

    The catalog also carries internal entries (``visibility`` "hide"/"none") that Codex
    never shows; they are left out. Codex asks its server for the models *this CLI
    version* supports, so an old CLI lists old models: the fix is a newer CLI.
    """
    entries = data.get("models", []) if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return []
    ranked: list[tuple[int, int, str]] = []
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            continue
        slug = item.get("slug")
        if not isinstance(slug, str) or not slug:
            continue
        if item.get("visibility", "list") != "list":
            continue
        priority = item.get("priority")
        rank = priority if isinstance(priority, int) and not isinstance(priority, bool) else 10**6
        ranked.append((rank, index, slug))
    return list(dict.fromkeys(slug for _, _, slug in sorted(ranked)))


def executable(preset: str) -> list[str] | None:
    """Resolve only a fixed official executable, never an arbitrary user command."""
    found = resolve_tool(preset)
    if not found:
        return None
    path = Path(found[0])
    if sys.platform == "win32" and path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
        if preset == "claude":
            native = (
                path.parent
                / "node_modules"
                / "@anthropic-ai"
                / "claude-code"
                / "bin"
                / "claude.exe"
            )
            if native.is_file():
                return [str(native)]
        package_paths = {
            "codex": ("@openai", "codex"),
            "claude": ("@anthropic-ai", "claude-code"),
            "gemini": ("@google", "gemini-cli"),
            "qwen": ("@qwen-code", "qwen-code"),
        }
        node_command = resolve_tool("node")
        node = node_command[0] if node_command else None
        package_root = path.parent.joinpath("node_modules", *package_paths[preset])
        if node:
            try:
                metadata = json.loads((package_root / "package.json").read_text(encoding="utf-8"))
                bin_value = metadata.get("bin") if isinstance(metadata, dict) else None
                target = bin_value.get(preset) if isinstance(bin_value, dict) else bin_value
                if isinstance(target, str) and target:
                    root = package_root.resolve()
                    entry = (package_root / target).resolve()
                    if entry.is_relative_to(root) and entry.is_file():
                        return [node, str(entry)]
            except (OSError, ValueError):
                pass
        # Never pass a diagnosis or arbitrary arguments through a Windows shell shim.
        return None
    return [str(path)]


def status(preset: str) -> dict[str, Any]:
    """Check installation and local auth status without contacting a model."""
    command = executable(preset)
    if command is None:
        return {"installed": False, "connected": False, "install": INSTALL[preset]}
    credential_files = {
        "gemini": Path(".gemini") / "oauth_creds.json",
        "qwen": Path(".qwen") / "oauth_creds.json",
    }
    if preset in credential_files:
        return {
            "installed": True,
            "connected": (Path.home() / credential_files[preset]).is_file(),
        }
    args = {"codex": ["login", "status"], "claude": ["auth", "status", "--json"]}.get(preset)
    if args is None:
        return {"installed": True, "connected": None, "message": "Use Test to check sign-in."}
    try:
        result = proc.run(
            command + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            env=_environment(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"installed": True, "connected": False, "message": "Could not check sign-in."}
    response: dict[str, Any] = {"installed": True, "connected": result.returncode == 0}
    if preset == "claude" and result.returncode == 0:
        try:
            data = json.loads(result.stdout)
            identity = data.get("email") if isinstance(data, dict) else None
            if isinstance(identity, str) and re.fullmatch(r"[^\s@]+@[^\s@]+", identity):
                response["identity"] = identity[:254]
        except (ValueError, TypeError):
            pass
    return response


def login(preset: str, state: Path) -> dict[str, Any]:
    """Start the official login process, without retaining its raw output or tokens."""
    command = executable(preset)
    if command is None:
        return {"started": False, "message": f"Install with: {INSTALL[preset]}"}
    if preset not in {"codex", "claude", "gemini", "qwen"}:
        return {"started": False, "message": "Sign in with the official CLI in a terminal."}
    if preset in _INTERACTIVE_LOGINS and sys.platform != "win32":
        return {
            "started": False,
            "message": "Run this CLI's sign-in in a visible Windows terminal.",
        }
    with _login_lock:
        existing = _logins.get(preset)
        if existing and existing.get("running"):
            return dict(existing)
        if preset in _INTERACTIVE_LOGINS and any(
            _logins.get(other, {}).get("running")
            for other in _INTERACTIVE_LOGINS
            if other != preset
        ):
            return {
                "started": False,
                "message": "Another interactive CLI sign-in is already running.",
            }
        record: dict[str, Any] = {"started": True, "running": True, "url": None, "code": None}
        _logins[preset] = record

    def work() -> None:
        args = {
            "codex": ["login", "--device-auth"],
            "claude": ["auth", "login", "--claudeai"],
            "gemini": [],
            "qwen": [],
        }[preset]
        try:
            if preset in _INTERACTIVE_LOGINS:
                process = proc.popen(
                    command + args,
                    long_job=True,
                    visible=True,
                    login_terminal=True,
                    env=_environment(),
                )
            else:
                process = proc.popen(
                    command + args,
                    long_job=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env=_environment(),
                )
            jobs.register(process, state)
            try:
                stream = process.stdout

                def read() -> None:
                    assert stream is not None
                    for line in iter(stream.readline, b""):
                        text = line.decode("utf-8", errors="replace")
                        url = re.search(r"https://(?:auth\.openai\.com|chatgpt\.com)/[^\s]+", text)
                        code = re.search(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,8}\b", text)
                        with _login_lock:
                            if url:
                                record["url"] = url.group(0).rstrip(".,)")
                            if code:
                                record["code"] = code.group(0)

                reader = threading.Thread(target=read, daemon=True) if stream is not None else None
                if reader is not None:
                    reader.start()
                try:
                    process.wait(timeout=600)
                except subprocess.TimeoutExpired:
                    _kill_tree(process)
                    process.wait()
                if reader is not None:
                    reader.join(timeout=1)
            finally:
                jobs.unregister(process)
        except OSError:
            with _login_lock:
                record["message"] = "Could not start the sign-in command."
        finally:
            with _login_lock:
                record["running"] = False
                record["finished_at"] = time.time()

    threading.Thread(target=work, name=f"synapse-{preset}-login", daemon=True).start()
    return dict(record)


UNSUPPORTED_ACCOUNT = b"no longer supported"
GEMINI_UNSUPPORTED = (
    "Google no longer allows this CLI for personal Google accounts. Use a Gemini API key instead."
)


def _unsupported_marker(preset: str) -> Path:
    from encomm_synapse.paths import default_config_dir

    return default_config_dir() / f"{preset}-account-unsupported"


def _mark_unsupported(preset: str, value: bool) -> None:
    """Remember (as a flag file, without any CLI output) that the account was refused."""
    marker = _unsupported_marker(preset)
    try:
        if value:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1\n", encoding="utf-8")
        else:
            marker.unlink(missing_ok=True)
    except OSError:
        return


def login_status(preset: str) -> dict[str, Any]:
    """Return safe progress fields from a login started by SYNAPSE."""
    with _login_lock:
        progress = dict(_logins.get(preset, {}))
    unsupported = preset == "gemini" and _unsupported_marker(preset).is_file()
    return {**progress, **status(preset), "unsupported": unsupported}


def _answer(raw: str, preset: str) -> str:
    try:
        value: Any = json.loads(raw)
    except ValueError:
        value = None
    if isinstance(value, dict):
        for key in ("result", "response", "text"):
            if isinstance(value.get(key), str):
                return str(value[key])
    if preset == "codex":
        answer = ""
        for line in raw.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            item = event.get("item", {}) if isinstance(event, dict) else {}
            if isinstance(item, dict) and item.get("type") == "agent_message":
                answer = str(item.get("text", ""))
        if answer:
            return answer
    if value is None and raw.strip() and not raw.lstrip().startswith("{"):
        return raw.strip()
    raise CliError("The CLI returned no final answer.")


def complete(provider: Provider, prompt: str, state: Path, timeout: float) -> str:
    """Ask one provider with no prompt on the command line."""
    preset = provider.cli
    if preset is None:
        raise CliError("A CLI preset is required.")
    command = executable(preset)
    if command is None:
        raise CliError(f"CLI unavailable. Install with: {INSTALL[preset]}")
    if not re.fullmatch(r"[A-Za-z0-9_.:/+-]{1,200}", provider.model):
        raise CliError("Invalid CLI model name.")
    if preset == "codex":
        args = [
            "exec",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--ephemeral",
            "--ignore-user-config",
            "--config",
            'web_search="disabled"',
            "--disable",
            "shell_tool",
            "--disable",
            "view_image",
            "--disable",
            "image_generation",
            "--disable",
            "in_app_browser",
            "--disable",
            "browser_use_external",
            "--disable",
            "browser_use_full_cdp_access",
            "--disable",
            "remote_plugin",
            "--disable",
            "code_mode_host",
            "--disable",
            "tool_suggest",
            "--disable",
            "skill_mcp_dependency_install",
            "--disable",
            "hooks",
            "--disable",
            "plugins",
            "--disable",
            "apps",
            "--disable",
            "browser_use",
            "--disable",
            "computer_use",
            "--disable",
            "multi_agent",
            "--json",
            "-m",
            provider.model,
            "-",
        ]
    elif preset == "claude":
        args = [
            "-p",
            "--model",
            provider.model,
            "--output-format",
            "json",
            "--tools",
            "",
            "--safe-mode",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--no-chrome",
        ]
    elif preset == "gemini":
        # The working directory is freshly created and empty; Gemini requires an
        # explicit trust decision before it will run there without a terminal.
        prompt = "Answer only; do not run tools.\n\n" + prompt
        args = [
            "-p",
            "",
            "--approval-mode",
            "plan",
            "--skip-trust",
            "-o",
            "json",
            "-m",
            provider.model,
        ]
    else:
        args = [
            "-p",
            "",
            "--approval-mode",
            "plan",
            "--safe-mode",
            "--max-tool-calls",
            "0",
            "-o",
            "json",
            "-m",
            provider.model,
        ]
    work_root = state / "cli-work"
    work_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="prompt-", dir=work_root) as directory:
        try:
            process = proc.popen(
                command + args,
                cwd=directory,
                long_job=True,
                prompt_stdin=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_environment(),
            )
        except OSError as exc:
            raise CliError(f"Could not start CLI: {type(exc).__name__}") from None
        jobs.register(process, state)
        try:
            try:
                output, errors = process.communicate(prompt.encode("utf-8"), timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_tree(process)
                process.communicate()
                raise CliError("CLI timed out.") from None
            if errors:
                # CLI stderr can contain third-party credentials that SYNAPSE must not read or log.
                with (state / "cli.log").open("a", encoding="utf-8", newline="\n") as log:
                    log.write(f"{preset}: stderr omitted to protect credentials\n")
            if process.returncode:
                if preset == "gemini" and UNSUPPORTED_ACCOUNT in errors.lower():
                    _mark_unsupported(preset, True)
                    raise CliError(GEMINI_UNSUPPORTED)
                raise CliError(f"CLI failed with exit code {process.returncode}.")
            if preset == "gemini":
                _mark_unsupported(preset, False)
            return _answer(output.decode("utf-8", errors="replace"), preset)
        finally:
            jobs.unregister(process)


_VERSION = re.compile(r"(\d+\.\d+\.\d+)")


def installed_version(preset: str) -> str | None:
    """Return the version the installed official CLI reports, if it reports one."""
    command = executable(preset)
    if not command:
        return None
    try:
        result = proc.run(
            command + ["--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_environment(),
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (
        result.stdout.decode("utf-8", errors="replace")
        if isinstance(result.stdout, bytes)
        else str(result.stdout)
    )
    found = _VERSION.search(text)
    return found.group(1) if found else None


def newer(latest: str | None, installed: str | None) -> bool:
    """Compare dotted versions numerically."""
    if not latest or not installed:
        return False
    try:
        return tuple(int(part) for part in latest.split(".")) > tuple(
            int(part) for part in installed.split(".")
        )
    except ValueError:
        return False
