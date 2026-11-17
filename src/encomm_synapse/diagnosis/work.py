"""Persistent verification copies and their isolated SQLite work states."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path, PurePosixPath

from encomm_synapse.graph.indexer import SKIP_DIRS, _discover
from encomm_synapse.paths import db_path

_TOKENS: dict[tuple[str, ...], str] = {}
_TOKEN_LOCK = threading.Lock()


def _session_token(secrets: tuple[str, ...]) -> str:
    # Random per-process tokens avoid persisting keys or hashes of keys in the cache.
    with _TOKEN_LOCK:
        return _TOKENS.setdefault(secrets, uuid.uuid4().hex)


def _safe_path(base: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("unsafe work path")
    path = base.joinpath(*relative.parts)
    if not path.resolve().is_relative_to(base.resolve()) or any(
        base.joinpath(*relative.parts[:index]).is_symlink()
        for index in range(1, len(relative.parts) + 1)
    ):
        raise ValueError("work path contains a symlink or escapes its root")
    return path


def _read_manifest(path: Path) -> set[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as exc:
        raise ValueError("invalid work manifest") from exc
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise ValueError("invalid work manifest")
    return set(data)


def _write_manifest(path: Path, entries: set[str]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(sorted(entries)) + "\n", encoding="utf-8", newline="\n")
    temporary.replace(path)


def restore(root: Path, work: Path, state: Path, secrets: tuple[str, ...]) -> None:
    """Restore the previously patched files, including removal of newly created files."""
    dirty = state / "dirty.json"
    for name in sorted(_read_manifest(dirty)):
        destination = _safe_path(work, name)
        try:
            source = _safe_path(root, name)
        except ValueError:
            if destination.is_file():
                destination.unlink()
            continue
        if source.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            if secrets:
                source_stat = source.stat()
                data = source.read_bytes()
                after = source.stat()
                if (source_stat.st_size, source_stat.st_mtime_ns) != (
                    after.st_size,
                    after.st_mtime_ns,
                ):
                    raise ValueError("target changed while scanning")
                if any(secret.encode("utf-8") in data for secret in secrets if secret):
                    raise ValueError("target contains configured credentials")
                destination.write_bytes(data)
                shutil.copymode(source, destination)
                os.utime(destination, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
            else:
                shutil.copy2(source, destination)
        elif destination.is_file():
            destination.unlink()
    _write_manifest(dirty, set())


def mark_dirty(state: Path, paths: list[str]) -> None:
    """Record paths before a patch can modify them, for recovery after interruption."""
    _write_manifest(state / "dirty.json", set(paths))


def sync(root: Path, work: Path, state: Path, secrets: tuple[str, ...]) -> list[str]:
    """Synchronize source files and scan only uncached or newly copied files."""
    root, work, state = root.resolve(), work.resolve(), state.resolve()
    if work.is_relative_to(root) or state.is_relative_to(root):
        raise ValueError("work and state must be outside target")
    work.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    manifest = state / "manifest.json"
    previous = _read_manifest(manifest)
    token = _session_token(secrets)
    needles = [secret.encode("utf-8") for secret in secrets if secret]
    copied: list[str] = []
    current: set[str] = set()
    with closing(sqlite3.connect(state / "secret-cache.sqlite")) as cache:
        cache.execute(
            "CREATE TABLE IF NOT EXISTS scans "
            "(path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, token TEXT)"
        )
        for name in _discover(root, state):
            relative = PurePosixPath(name)
            if relative.is_absolute() or ".." in relative.parts or set(relative.parts) & SKIP_DIRS:
                continue
            try:
                source = _safe_path(root, name)
            except ValueError:
                continue
            if not source.is_file():
                continue
            destination = _safe_path(work, name)
            source_stat = source.stat()
            destination_stat = destination.stat() if destination.is_file() else None
            copy_needed = destination_stat is None or (
                source_stat.st_size,
                source_stat.st_mtime_ns,
            ) != (destination_stat.st_size, destination_stat.st_mtime_ns)
            cached = cache.execute(
                "SELECT 1 FROM scans WHERE path=? AND size=? AND mtime=? AND token=?",
                (name, source_stat.st_size, source_stat.st_mtime_ns, token),
            ).fetchone()
            data: bytes | None = None
            if needles and (copy_needed or cached is None):
                data = source.read_bytes()
                after = source.stat()
                if (source_stat.st_size, source_stat.st_mtime_ns) != (
                    after.st_size,
                    after.st_mtime_ns,
                ):
                    raise ValueError("target changed while scanning")
                if any(needle in data for needle in needles):
                    raise ValueError("target contains configured credentials")
            if copy_needed:
                destination.parent.mkdir(parents=True, exist_ok=True)
                if data is None:
                    shutil.copy2(source, destination)
                else:
                    destination.write_bytes(data)
                    shutil.copymode(source, destination)
                    os.utime(destination, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
                copied.append(name)
            if needles and (copy_needed or cached is None):
                cache.execute(
                    "INSERT OR REPLACE INTO scans(path,size,mtime,token) VALUES(?,?,?,?)",
                    (name, source_stat.st_size, source_stat.st_mtime_ns, token),
                )
            current.add(name)
        for name in previous - current:
            destination = _safe_path(work, name)
            if destination.is_file():
                destination.unlink()
            cache.execute("DELETE FROM scans WHERE path=?", (name,))
        cache.commit()
    # Tests may create additional files in their copy. Remove non-excluded extras.
    for current_dir, directories, filenames in os.walk(work, topdown=True, followlinks=False):
        folder = Path(current_dir)
        for dirname in directories:
            destination = folder / dirname
            if destination.is_symlink():
                destination.unlink()
        directories[:] = [
            dirname
            for dirname in directories
            if dirname not in SKIP_DIRS
            and not (folder / dirname).is_symlink()
            and (folder / dirname).exists()
        ]
        for filename in filenames:
            destination = folder / filename
            name = destination.relative_to(work).as_posix()
            if name not in current and not set(PurePosixPath(name).parts) & SKIP_DIRS:
                if destination.is_symlink():
                    destination.unlink()
                else:
                    _safe_path(work, name).unlink()
    _write_manifest(manifest, current)
    return copied


def backup_state(state: Path, work_state: Path) -> None:
    """Take an online SQLite backup, including committed WAL data."""
    work_state.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(db_path(state))) as source,
        closing(sqlite3.connect(db_path(work_state))) as target,
    ):
        source.backup(target)
