"""Per-target state locations (ADR-001 D1)."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path


def target_id(root: Path) -> str:
    """Return the first 16 hex characters of SHA-256 of the resolved target path."""
    resolved = root.resolve().as_posix()
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]


def default_config_dir() -> Path:
    """Return the SYNAPSE configuration directory for this user."""
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "synapse"
    xdg_state_home = os.environ.get("XDG_STATE_HOME")
    if xdg_state_home:
        return Path(xdg_state_home) / "synapse"
    return Path.home() / ".local" / "state" / "synapse"


def default_state_dir(root: Path) -> Path:
    """Return the state directory for ``root`` according to the platform convention."""
    return default_config_dir() / target_id(root)


def db_path(state_dir: Path) -> Path:
    """Return the SQLite database path inside ``state_dir``."""
    return state_dir / "synapse.db"
