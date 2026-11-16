"""Content-addressed snapshots and node-scoped change diffs."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import uuid
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

if TYPE_CHECKING:
    from collections.abc import Mapping

MAX_TEXT_BYTES = 1_000_000
DEFAULT_BLOB_CAP = 300_000_000
KEEP_CHANGES = 2000


def text_blob(data: bytes) -> bool:
    """Recognize bounded UTF-8 text, excluding binary data."""
    if len(data) > MAX_TEXT_BYTES or b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def put_blob(state: Path, data: bytes) -> str:
    """Store a compressed blob under its content hash and return that hash."""
    digest = hashlib.sha256(data).hexdigest()
    directory = state / "blobs"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / digest
    if not target.exists():
        temporary = directory / f".{digest}.{uuid.uuid4().hex}.tmp"
        try:
            temporary.write_bytes(zlib.compress(data))
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return digest


def save_versions(state: Path, store: Store, seq: int, changes: Mapping[str, bytes | None]) -> None:
    """Save eligible contents and deletions against the event for an indexing pass."""
    versions: dict[str, str | None] = {}
    for path, data in changes.items():
        if data is None:
            versions[path] = None
        elif text_blob(data):
            versions[path] = put_blob(state, data)
    if versions:
        store.add_file_versions(seq, versions)


def version_pair(store: Store, seq: int, path: str) -> tuple[str | None, str | None]:
    """Return the previous and current content hashes for ``path`` at ``seq``."""
    rows = [(number, sha) for number, name, sha in store.file_versions() if name == path]
    before = next((sha for number, sha in reversed(rows) if number < seq), None)
    after = next((sha for number, sha in reversed(rows) if number == seq), None)
    return before, after


def _cap(state: Path) -> int:
    try:
        raw = json.loads((state / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_BLOB_CAP
    value = raw.get("blob_max_bytes") if isinstance(raw, dict) else None
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else DEFAULT_BLOB_CAP
    )


def prune_blobs(state: Path, *, keep_changes: int = KEEP_CHANGES) -> None:
    """Remove oldest unprotected blobs until under the cap, if possible."""
    directory = state / "blobs"
    if not directory.is_dir():
        return
    with Store(db_path(state)) as store:
        versions = store.file_versions()
    sequences = sorted({seq for seq, _, _ in versions})
    recent = set(sequences[-keep_changes:]) if keep_changes > 0 else set()
    protected = {sha for seq, _, sha in versions if seq in recent and sha is not None}
    latest: dict[str, str | None] = {}
    previous: dict[str, str | None] = {}
    for seq, path, sha in versions:
        if seq in recent and path not in previous:
            previous[path] = latest.get(path)
        latest[path] = sha
    protected.update(sha for sha in [*latest.values(), *previous.values()] if sha is not None)
    blobs = [item for item in directory.iterdir() if item.is_file() and len(item.name) == 64]
    blobs.sort(key=lambda item: (item.stat().st_mtime_ns, item.name))
    total = sum(item.stat().st_size for item in blobs)
    cap = _cap(state)
    for blob in blobs:
        if total <= cap:
            break
        if blob.name not in protected:
            size = blob.stat().st_size
            blob.unlink()
            total -= size


def _read_blob(state: Path, sha: str | None) -> str | None:
    if sha is None:
        return ""
    if len(sha) != 64 or any(char not in "0123456789abcdef" for char in sha):
        return None
    try:
        return zlib.decompress((state / "blobs" / sha).read_bytes()).decode("utf-8")
    except (OSError, ValueError, zlib.error):
        return None


def _slice(text: str, bounds: Any) -> list[str]:
    lines = text.splitlines(keepends=True)
    if not isinstance(bounds, (tuple, list)) or len(bounds) != 2:
        return lines
    start, end = bounds
    if not isinstance(start, int) or not isinstance(end, int):
        return lines
    return lines[max(start - 1, 0) : max(end, 0)]


def _offset_hunk(line: str, before: Any, after: Any) -> str:
    """Translate a slice-relative unified hunk header back to file line numbers."""
    match = re.match(r"^@@ -(\d+)(,\d+)? \+(\d+)(,\d+)? @@", line)
    if match is None:
        return line
    old_offset = before[0] - 1 if isinstance(before, (list, tuple)) and before else 0
    new_offset = after[0] - 1 if isinstance(after, (list, tuple)) and after else 0
    old_start = int(match.group(1)) + old_offset
    new_start = int(match.group(3)) + new_offset
    header = f"@@ -{old_start}{match.group(2) or ''} +{new_start}{match.group(4) or ''} @@"
    return header + line[match.end() :]


def change_diff(state: Path, seq: int, node_id: str | None = None) -> str:
    """Return node-scoped unified diffs for a ``node.changed`` event."""
    with Store(db_path(state)) as store:
        events = store.events_since(seq - 1)
    event = next((item for item in events if item.seq == seq), None)
    if event is None or event.type != "node.changed":
        raise ValueError("unknown change")
    entries = event.payload.get("changes", [])
    result: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or (node_id is not None and entry.get("id") != node_id):
            continue
        before = _read_blob(state, entry.get("before_sha"))
        after = _read_blob(state, entry.get("after_sha"))
        unavailable = (entry.get("before_lines") and not entry.get("before_sha")) or (
            entry.get("after_lines") and not entry.get("after_sha")
        )
        if before is None or after is None or unavailable:
            result.append(f"Snapshot for {entry.get('id')} was pruned or is unavailable.\n")
            continue
        old = _slice(before, entry.get("before_lines")) if entry.get("before_lines") else []
        new = _slice(after, entry.get("after_lines")) if entry.get("after_lines") else []
        path = str(entry.get("path", ""))
        diff = difflib.unified_diff(old, new, fromfile=f"a/{path}", tofile=f"b/{path}")
        result.append(
            "".join(
                _offset_hunk(line, entry.get("before_lines"), entry.get("after_lines"))
                for line in diff
            )
        )
    if not result:
        raise ValueError("unknown node change")
    return "\n".join(result)
