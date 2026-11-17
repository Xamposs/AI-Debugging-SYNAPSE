"""Validated, atomic user-level configuration for diagnosis providers."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from encomm_synapse.paths import default_config_dir

MASK = "••••"


class Provider(BaseModel):
    """One explicitly configured HTTP endpoint or official subscription CLI."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["openai", "anthropic", "cli"]
    base_url: str
    cli: Literal["codex", "claude", "gemini", "qwen"] | None = None
    model: str = Field(min_length=1)
    api_key: str | None = None
    api_key_env: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    max_tokens: int | None = Field(default=None, gt=0)

    @field_validator("base_url")
    @classmethod
    def check_url(cls, value: str) -> str:
        if not value:
            return value
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("base_url must be an HTTP(S) URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("base_url must not contain credentials, a query or fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def check_transport(self) -> Provider:
        if self.kind == "cli":
            if (
                self.cli is None
                or self.base_url
                or self.api_key
                or self.api_key_env
                or self.headers
            ):
                raise ValueError(
                    "CLI providers require a preset and cannot contain HTTP credentials"
                )
        elif not self.base_url or self.cli is not None:
            raise ValueError("HTTP providers require an endpoint and cannot contain a CLI preset")
        return self

    def key(self) -> str | None:
        """Resolve an environment key in preference to a stored literal."""
        return (os.environ.get(self.api_key_env) if self.api_key_env else None) or self.api_key


class Roles(BaseModel):
    """Provider names assigned to independent models and optional arbiter."""

    model_config = ConfigDict(extra="forbid")
    a: str | None = None
    b: str | None = None
    arbiter: str | None = None


class LlmConfig(BaseModel):
    """Per-user diagnosis configuration."""

    model_config = ConfigDict(extra="forbid")
    providers: dict[str, Provider] = Field(default_factory=dict)
    favorites: list[str] = Field(default_factory=list)
    roles: Roles = Field(default_factory=Roles)
    max_rounds: int = Field(default=2, ge=0, le=10)
    timeout_s: float = Field(default=180, gt=0)
    max_context_chars: int = Field(default=60000, ge=1)
    auto_diagnose: bool = False
    default_mode: Literal["single", "pair", "pair_arbiter", "panel"] | None = None
    rules: str = ""

    @model_validator(mode="after")
    def check_roles(self) -> LlmConfig:
        if any(name not in self.providers for name in self.favorites):
            raise ValueError("favorites refer to an unknown provider")
        for role, name in self.roles.model_dump().items():
            if name is not None and name not in self.providers:
                raise ValueError(f"roles.{role} refers to an unknown provider")
        if self.roles.b and not self.roles.a:
            raise ValueError("roles.a is required when roles.b is set")
        if self.roles.arbiter and not self.roles.b:
            raise ValueError("roles.b is required when roles.arbiter is set")
        return self


MODES = ("single", "pair", "pair_arbiter", "panel")


def mode_options(config: LlmConfig) -> dict[str, dict[str, Any]]:
    """Describe role availability and the true upper bound, including retries and follow-ups."""
    required = {
        "single": ("a",),
        "pair": ("a", "b"),
        "pair_arbiter": ("a", "b", "arbiter"),
        "panel": ("a", "b", "arbiter"),
    }
    asks = {
        "single": 2,
        "pair": 2 * (1 + config.max_rounds),
        "pair_arbiter": 2 * (1 + config.max_rounds) + 1,
        "panel": 6,
    }
    assigned = config.roles.model_dump()
    return {
        mode: {
            "available": all(assigned[role] for role in roles),
            "reason": ", ".join(
                f"role {role} is not configured" for role in roles if not assigned[role]
            ),
            "max_calls": asks[mode] * 3,
        }
        for mode, roles in required.items()
    }


def select_mode(config: LlmConfig, mode: str | None = None) -> str:
    """Resolve and validate a per-run mode against the configured roles."""
    options = mode_options(config)
    selected = mode or config.default_mode
    if selected is None:
        selected = (
            "pair_arbiter" if config.roles.arbiter else "pair" if config.roles.b else "single"
        )
    if selected not in options:
        raise ValueError("invalid diagnosis mode")
    if not options[selected]["available"]:
        raise ValueError(str(options[selected]["reason"]))
    return selected


def load_config(config_dir: Path | None = None) -> LlmConfig:
    """Read configuration; a missing file means no providers are configured."""
    path = (config_dir or default_config_dir()) / "llm.json"
    if not path.exists():
        return LlmConfig()
    return LlmConfig.model_validate_json(path.read_text(encoding="utf-8"))


def save_config(config: LlmConfig, config_dir: Path | None = None) -> None:
    """Atomically replace the user configuration, with owner-only permissions."""
    directory = config_dir or default_config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".llm.", suffix=".tmp", dir=directory)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(config.model_dump_json(indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / "llm.json")
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def mask(value: str | None) -> str | None:
    """Mask a secret without revealing a complete short secret."""
    if not value:
        return value
    return MASK + (value[-4:] if len(value) > 4 else "")


def public_config(config: LlmConfig) -> dict[str, object]:
    """Return a configuration suitable for browser/API use."""
    data = config.model_dump(mode="json")
    for name, provider in config.providers.items():
        data["providers"][name]["api_key"] = mask(provider.api_key)
        data["providers"][name]["headers"] = {k: mask(v) for k, v in provider.headers.items()}
    hidden = secrets(config)

    def clean(value: object) -> object:
        if isinstance(value, str):
            return redact(value, hidden)
        if isinstance(value, dict):
            return {redact(str(key), hidden): clean(item) for key, item in value.items()}
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return {str(key): clean(value) for key, value in data.items()}


def merge_masks(raw: dict[str, object], old: LlmConfig) -> LlmConfig:
    """Preserve stored secrets when a browser submits the displayed masks."""
    copied = json.loads(json.dumps(raw))
    providers = copied.get("providers", {})
    if isinstance(providers, dict):
        for name, item in providers.items():
            if not isinstance(item, dict) or name not in old.providers:
                continue
            previous = old.providers[name]
            if isinstance(item.get("api_key"), str) and item["api_key"].startswith(MASK):
                item["api_key"] = previous.api_key
            headers = item.get("headers")
            if isinstance(headers, dict):
                for key, value in headers.items():
                    if isinstance(value, str) and value.startswith(MASK):
                        headers[key] = previous.headers.get(key, "")
    return LlmConfig.model_validate(copied)


def secrets(config: LlmConfig) -> list[str]:
    """Collect configured secret values for output redaction."""
    values = {value for p in config.providers.values() for value in [p.api_key, p.key()] if value}
    values.update(value for p in config.providers.values() for value in p.headers.values() if value)
    return sorted(values, key=len, reverse=True)


def redact(text: str, values: list[str]) -> str:
    """Remove configured secret values from arbitrary model and tool output."""
    for value in values:
        text = text.replace(value, "[REDACTED]")
    return text
