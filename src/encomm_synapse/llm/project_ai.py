"""Per-project diagnosis choices referencing centrally configured providers."""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from encomm_synapse.llm.config import LlmConfig, Roles, select_mode


class ProjectAI(BaseModel):
    """The project-specific mode and model roles, without provider credentials."""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["single", "pair", "pair_arbiter", "panel"]
    roles: Roles


def load_project_ai(state: Path) -> ProjectAI | None:
    """Read a project choice, or return None to use the central default."""
    path = state / "ai.json"
    if not path.is_file():
        return None
    return ProjectAI.model_validate_json(path.read_text(encoding="utf-8"))


def resolve_project_ai(config: LlmConfig, state: Path) -> tuple[LlmConfig, bool]:
    """Apply a validated project choice without changing the central configuration."""
    choice = load_project_ai(state)
    if choice is None:
        return config, True
    data = config.model_dump()
    data["roles"] = choice.roles.model_dump()
    data["default_mode"] = choice.mode
    selected = LlmConfig.model_validate(data)
    select_mode(selected, choice.mode)
    return selected, False


def save_project_ai(state: Path, choice: ProjectAI, config: LlmConfig) -> None:
    """Validate references and atomically write a project choice."""
    data = config.model_dump()
    data["roles"] = choice.roles.model_dump()
    data["default_mode"] = choice.mode
    selected = LlmConfig.model_validate(data)
    select_mode(selected, choice.mode)
    state.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".ai.", suffix=".tmp", dir=state)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(choice.model_dump_json(indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, state / "ai.json")
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
