"""Read-only diagnostics for local project prerequisites."""

from __future__ import annotations

import json
import shlex
import sys
import time
from pathlib import Path
from typing import Any

from encomm_synapse.graph.indexer import _discover
from encomm_synapse.graph.languages import detect_language, downloaded_languages
from encomm_synapse.llm.client import LlmError, complete
from encomm_synapse.llm.config import load_config, redact, secrets
from encomm_synapse.runner.adapters import (
    detect_adapters,
    resolve_tool,
)
from encomm_synapse.runner.adapters import (
    load_config as load_test_config,
)

INFORMATIONAL_GRAMMARS = frozenset(
    {
        "json",
        "yaml",
        "toml",
        "csv",
        "markdown",
        "vimdoc",
        "diff",
        "html",
        "xml",
        "css",
        "ini",
        "properties",
        "requirements",
        "bibtex",
        "rst",
    }
)


def _mcp_registration(root: Path) -> dict[str, str]:
    path = str(root.resolve())
    args = json.dumps(["mcp", path], ensure_ascii=False)
    codex = f'[mcp_servers.synapse]\ncommand = "synapse"\nargs = {args}'
    if sys.platform == "win32":
        argument = '"' + path.replace("`", "``").replace("$", "`$").replace('"', '`"') + '"'
    else:
        argument = shlex.quote(path)
    claude = f"claude mcp add synapse -- synapse mcp {argument}"
    opencode = json.dumps(
        {"mcp": {"synapse": {"type": "local", "command": ["synapse", "mcp", path]}}},
        ensure_ascii=False,
        indent=2,
    )
    return {"Codex": codex, "Claude Code": claude, "OpenCode": opencode}


def inspect(root: Path, state: Path, *, online: bool = False) -> dict[str, Any]:
    """Inspect prerequisites without writing into the target or revealing credentials."""
    languages = sorted({lang for path in _discover(root) if (lang := detect_language(path))})
    present = downloaded_languages()
    grammars = [
        {
            "language": lang,
            "status": "ok"
            if lang in present
            else "warning"
            if lang in INFORMATIONAL_GRAMMARS
            else "missing",
        }
        for lang in languages
    ]
    adapters = [
        {
            "name": adapter.name,
            "status": "ok" if adapter.available else "missing",
            "missing_tool": adapter.missing_tool,
        }
        for adapter in detect_adapters(root, load_test_config(state))
    ]
    providers: list[dict[str, Any]] = []
    hidden: list[str] = []
    try:
        config = load_config()
        hidden = secrets(config)
        for name, provider in config.providers.items():
            local = provider.base_url.startswith(("http://127.0.0.1:", "http://localhost:"))
            row: dict[str, Any] = {
                "name": redact(name, hidden),
                "status": "ok" if provider.key() or local else "missing",
                "key_present": bool(provider.key()),
            }
            if online:
                start = time.monotonic()
                try:
                    tiny_provider = provider.model_copy(update={"max_tokens": 8})
                    complete(tiny_provider, "Reply briefly.", "Say OK.", min(config.timeout_s, 10))
                    row["online"] = "ok"
                    row["latency_ms"] = int((time.monotonic() - start) * 1000)
                except LlmError as exc:
                    row["status"] = "missing"
                    row["online"] = "error"
                    row["error"] = redact(str(exc), hidden)
            providers.append(row)
        if not providers:
            providers.append({"name": "none configured", "status": "warning"})
    except (OSError, ValueError):
        providers.append({"name": "configuration invalid", "status": "missing"})
    size = (
        sum(path.stat().st_size for path in state.rglob("*") if path.is_file())
        if state.exists()
        else 0
    )
    result: dict[str, Any] = {
        "python": {
            "version": sys.version.split()[0],
            "status": "ok" if sys.version_info >= (3, 12) else "missing",
        },
        "grammars": grammars,
        "adapters": adapters,
        "git": {"status": "ok" if resolve_tool("git") else "missing"},
        "providers": providers,
        "mcp": _mcp_registration(root),
        "state": {"path": str(state.resolve()), "size_bytes": size, "status": "ok"},
    }
    from encomm_synapse.checks.runner import detect

    result["checkers"] = [
        {
            "name": checker.name,
            "status": "ok" if checker.available else "missing",
            "missing_tool": None if checker.available else checker.tool,
        }
        for checker in detect(root, state)
    ]

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return redact(value, hidden)
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {redact(str(key), hidden): clean(item) for key, item in value.items()}
        return value

    return {key: clean(value) for key, value in result.items()}


def missing(report: dict[str, Any]) -> bool:
    """Return whether any required item is missing."""
    return any(
        item.get("status") == "missing"
        for key in ("python", "git", "state")
        for item in [report[key]]
    ) or any(
        item.get("status") == "missing"
        for key in ("grammars", "adapters", "providers")
        for item in report[key]
    )
