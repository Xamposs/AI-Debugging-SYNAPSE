"""Maintain an incremental source-only shadow without removing tool build outputs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path, PurePosixPath

from encomm_synapse.graph.indexer import _discover


def sync_shadow(root: Path, state_dir: Path) -> Path:
    """Synchronize discovered source files into ``state_dir/shadow``."""
    root = root.resolve()
    state_dir = state_dir.resolve()
    if state_dir == root or state_dir.is_relative_to(root):
        raise ValueError("shadow state directory must be outside the target")
    shadow = state_dir / "shadow"
    shadow.mkdir(parents=True, exist_ok=True)
    manifest = state_dir / "shadow-manifest.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        previous = (
            {item for item in data if isinstance(item, str)} if isinstance(data, list) else set()
        )
    except (OSError, ValueError):
        previous = set()
    current: set[str] = set()
    for name in _discover(root, state_dir):
        rel = PurePosixPath(name)
        if rel.is_absolute() or ".." in rel.parts:
            continue
        source = root.joinpath(*rel.parts)
        if source.is_symlink() or not source.is_file():
            continue
        try:
            source.resolve().relative_to(root)
        except (OSError, ValueError):
            continue
        destination = shadow.joinpath(*rel.parts)
        # A tool-created symlink must never redirect a write out of the shadow.
        try:
            destination.resolve().relative_to(shadow)
        except (OSError, ValueError):
            raise ValueError(f"shadow path escapes the shadow: {name}") from None
        destination.parent.mkdir(parents=True, exist_ok=True)
        src_stat = source.stat()
        dst_stat = destination.stat() if destination.is_file() else None
        if dst_stat is None or (src_stat.st_size, src_stat.st_mtime_ns) != (
            dst_stat.st_size,
            dst_stat.st_mtime_ns,
        ):
            shutil.copy2(source, destination)
        current.add(rel.as_posix())
    for name in previous - current:
        rel = PurePosixPath(name)
        if rel.is_absolute() or ".." in rel.parts:
            continue
        path = shadow.joinpath(*rel.parts)
        try:
            path.resolve().relative_to(shadow)
        except (OSError, ValueError):
            continue
        if path.is_file() or path.is_symlink():
            path.unlink()
    manifest.write_text(json.dumps(sorted(current)) + "\n", encoding="utf-8", newline="\n")
    return shadow
