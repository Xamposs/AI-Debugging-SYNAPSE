"""Minimal HTTP clients for configured OpenAI-compatible and Anthropic endpoints."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from encomm_synapse.llm.config import Provider, redact


class LlmError(RuntimeError):
    """A provider could not return a usable answer."""


class Completion(str):
    """Text with any numeric token usage returned by the provider."""

    usage: dict[str, int]

    def __new__(cls, text: str, usage: dict[str, int]) -> Completion:
        instance = super().__new__(cls, text)
        instance.usage = usage
        return instance


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def complete(
    provider: Provider,
    system: str,
    user: str,
    timeout: float,
    *,
    history: Sequence[tuple[str, str]] = (),
    state: Path | None = None,
) -> str:
    """Send one request; redirects are refused to keep credentials at the configured endpoint."""
    if any(role not in {"user", "assistant"} for role, _ in history):
        raise ValueError("invalid conversation role")
    if provider.kind == "cli":
        from encomm_synapse.llm.cli import CliError
        from encomm_synapse.llm.cli import complete as cli_complete
        from encomm_synapse.paths import default_config_dir

        prompt = "\n\n".join([system, *(f"{role}: {text}" for role, text in history), user])
        try:
            return cli_complete(provider, prompt, state or default_config_dir(), timeout)
        except CliError as exc:
            raise LlmError(str(exc)) from None
    key = provider.key()
    headers = {"content-type": "application/json", **provider.headers}
    messages = [{"role": role, "content": content} for role, content in history]
    messages.append({"role": "user", "content": user})
    if provider.kind == "openai":
        endpoint = provider.base_url + "/chat/completions"
        if key:
            headers["Authorization"] = "Bearer " + key
        body: dict[str, Any] = {
            "model": provider.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "temperature": 0,
        }
        if provider.max_tokens is not None:
            body["max_tokens"] = provider.max_tokens
    else:
        endpoint = provider.base_url + "/v1/messages"
        if key:
            headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
        body = {
            "model": provider.model,
            "max_tokens": provider.max_tokens or 8192,
            "system": system,
            "messages": messages,
        }
    values = [value for value in [key, *provider.headers.values()] if value]
    try:
        request = urllib.request.Request(
            endpoint, json.dumps(body).encode("utf-8"), headers=headers, method="POST"
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(request, timeout=timeout) as response:
            raw = json.loads(response.read().decode("utf-8"))
        if provider.kind == "openai":
            result = raw["choices"][0]["message"]["content"]
        else:
            result = "".join(
                block.get("text", "") for block in raw["content"] if block.get("type") == "text"
            )
        if not isinstance(result, str):
            raise ValueError("answer was not text")
        raw_usage = raw.get("usage", {})
        usage = (
            {str(name): amount for name, amount in raw_usage.items() if isinstance(amount, int)}
            if isinstance(raw_usage, dict)
            else {}
        )
        return Completion(redact(result, values), usage)
    except urllib.error.HTTPError as exc:
        raise LlmError(f"provider HTTP {exc.code}") from None
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        raise LlmError(redact(f"provider request failed: {exc}", values)) from None
