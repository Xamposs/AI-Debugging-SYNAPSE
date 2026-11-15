"""Read-only diagnostics for local project prerequisites."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

from encomm_synapse.graph.indexer import _discover
from encomm_synapse.graph.languages import detect_language, downloaded_languages
from encomm_synapse.llm.client import LlmError, complete
from encomm_synapse.llm.config import load_config
from encomm_synapse.runner.adapters import (
    detect_adapters,
    resolve_tool,
)
from encomm_synapse.runner.adapters import (
    load_config as load_test_config,
)


def inspect(root: Path, state: Path, *, online: bool = False) -> dict[str, Any]:
    """Inspect prerequisites without writing into the target or revealing credentials."""
    languages = sorted({lang for path in _discover(root) if (lang := detect_language(path))})
    present = downloaded_languages()
    grammars = [
        {"language": lang, "status": "ok" if lang in present else "missing"} for lang in languages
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
    try:
        config = load_config()
        for name, provider in config.providers.items():
            local = provider.base_url.startswith(("http://127.0.0.1:", "http://localhost:"))
            row: dict[str, Any] = {
                "name": name,
                "status": "ok" if provider.key() or local else "missing",
                "key_present": bool(provider.key()),
            }
            if online:
                start = time.monotonic()
                try:
                    complete(provider, "Reply briefly.", "Say OK.", min(config.timeout_s, 10))
                    row["latency_ms"] = int((time.monotonic() - start) * 1000)
                except LlmError:
                    row["status"] = "missing"
                    row["online"] = "request failed"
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
    command = ["synapse", "mcp", str(root.resolve())]
    return {
        "python": {
            "version": sys.version.split()[0],
            "status": "ok" if sys.version_info >= (3, 12) else "missing",
        },
        "grammars": grammars,
        "adapters": adapters,
        "git": {"status": "ok" if resolve_tool("git") else "missing"},
        "providers": providers,
        "mcp": {name: command for name in ("Codex", "Claude Code", "OpenCode")},
        "state": {"path": str(state.resolve()), "size_bytes": size, "status": "ok"},
    }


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
