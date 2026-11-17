"""Explicit user-requested provider model discovery."""

from __future__ import annotations

import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from encomm_synapse.llm.client import _NoRedirect
from encomm_synapse.llm.config import Provider

LOCAL_PORTS = (11434, 1234, 8080, 8000)


def models(provider: Provider, timeout: float = 1.5) -> list[str]:
    """List model IDs at a configured endpoint without redirects or environment proxies."""
    if provider.kind == "cli":
        from encomm_synapse.llm.cli import models as cli_models

        return cli_models(provider.cli or "codex")
    url = provider.base_url + ("/models" if provider.kind == "openai" else "/v1/models")
    headers = dict(provider.headers)
    if provider.key():
        headers["Authorization" if provider.kind == "openai" else "x-api-key"] = (
            "Bearer " if provider.kind == "openai" else ""
        ) + (provider.key() or "")
    if provider.kind == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
    request = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=timeout) as response:
        data: Any = json.loads(response.read(1_000_000).decode("utf-8"))
    entries = data.get("data", []) if isinstance(data, dict) else []
    return [
        item["id"] for item in entries if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]


def local_models() -> list[dict[str, object]]:
    """Probe only the fixed loopback ports, concurrently."""

    def probe(port: int) -> dict[str, object] | None:
        url = f"http://127.0.0.1:{port}/v1"
        try:
            ids = models(Provider(kind="openai", base_url=url, model="discovery"))
        except (OSError, ValueError, TypeError):
            return None
        return {"base_url": url, "models": ids}

    with ThreadPoolExecutor(max_workers=len(LOCAL_PORTS)) as pool:
        return [item for item in pool.map(probe, LOCAL_PORTS) if item is not None]
