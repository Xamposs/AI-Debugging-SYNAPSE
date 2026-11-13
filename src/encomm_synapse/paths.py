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


def default_state_dir(root: Path) -> Path:
    """Return the state directory for ``root`` according to the platform convention."""
    if sys.platform == "win32":
        base = Path(os.environ["LOCALAPPDATA"]) / "synapse"
    else:
        xdg_state_home = os.environ.get("XDG_STATE_HOME")
        if xdg_state_home:
            base = Path(xdg_state_home) / "synapse"
        else:
            base = Path.home() / ".local" / "state" / "synapse"
    return base / target_id(root)


def db_path(state_dir: Path) -> Path:
    """Return the SQLite database path inside ``state_dir``."""
    return state_dir / "synapse.db"
