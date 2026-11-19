"""Synchronize connected subscription accounts into shared model configuration."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Literal, TypeGuard

from encomm_synapse.llm import cli
from encomm_synapse.llm.config import Provider, load_config, save_config

Preset = Literal["codex", "claude", "gemini", "qwen"]

ACCOUNT_LABELS: dict[Preset, str] = {
    "codex": "ChatGPT / Codex subscription",
    "claude": "Claude subscription",
    "gemini": "Gemini subscription",
    "qwen": "Qwen subscription",
}

_config_lock = threading.Lock()


def is_account_preset(preset: str) -> TypeGuard[Preset]:
    """Narrow a route value to one of the supported subscription accounts."""
    return preset in ACCOUNT_LABELS


def provider_name(preset: Preset, model: str) -> str:
    """Return the stable provider name for one account model."""
    return f"{ACCOUNT_LABELS[preset]} · {model}"


def sync_account(preset: Preset, config_dir: Path, *, connected: bool | None = None) -> bool:
    """Register a connected account's available models without replacing user choices."""
    if preset not in ACCOUNT_LABELS:
        raise ValueError("unknown subscription account")
    if connected is None:
        status = cli.status(preset)
        connected = status.get("installed") is True and status.get("connected") is True
    if not connected:
        return False

    models = cli.models(preset)
    with _config_lock:
        config = load_config(config_dir)
        changed = False
        for model in models:
            name = provider_name(preset, model)
            if name in config.providers:
                continue
            config.providers[name] = Provider(kind="cli", cli=preset, base_url="", model=model)
            changed = True

        # Keep the account's models in the order the CLI lists them now (newest first for
        # Codex); models the CLI no longer lists stay (a role may use them) but go last.
        own = [
            name
            for name, provider in config.providers.items()
            if provider.kind == "cli" and provider.cli == preset
        ]
        current = [provider_name(preset, model) for model in models]
        ordered = [name for name in current if name in own] + [
            name for name in own if name not in current
        ]
        if own and ordered != own:
            first = list(config.providers).index(own[0])
            rest = [
                (name, provider)
                for name, provider in config.providers.items()
                if name not in set(own)
            ]
            block = [(name, config.providers[name]) for name in ordered]
            config.providers = dict(rest[:first] + block + rest[first:])
            changed = True

        if config.roles.a is None:
            account_names = [
                name
                for name, provider in config.providers.items()
                if provider.kind == "cli" and provider.cli == preset
            ]
            if account_names:
                config.roles.a = account_names[0]
                config.default_mode = "single"
                changed = True

        if changed:
            save_config(config, config_dir)
        return changed


def sync_all(config_dir: Path) -> dict[Preset, bool]:
    """Synchronize every locally connected account; status checks never request models."""
    return {preset: sync_account(preset, config_dir) for preset in ACCOUNT_LABELS}
