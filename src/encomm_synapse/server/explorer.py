"""Read-only, bounded project explorer and source access."""

from __future__ import annotations

import difflib
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import FastAPI, HTTPException, Query

from encomm_synapse.graph.indexer import _discover
from encomm_synapse.live.snapshots import _read_blob, text_blob
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

MAX_BYTES = 1_000_000
MAX_LINES = 500


def _target(root: Path, relative: str) -> Path:
    parts = PurePosixPath(relative)
    if (
        not relative
        or "\\" in relative
        or "\0" in relative
        or ":" in relative
        or parts.is_absolute()
        or any(part in {"..", "."} for part in relative.split("/"))
    ):
        raise HTTPException(status_code=400, detail="invalid path")
    try:
        target = root.joinpath(*parts.parts).resolve(strict=True)
        if not target.is_relative_to(root.resolve()) or not target.is_file():
            raise HTTPException(status_code=400, detail="path must be a file inside the project")
        return target
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="file not found") from exc


def install_explorer(app: FastAPI, root: Path, state: Path) -> None:
    @app.get("/api/explorer")
    def explorer() -> dict[str, Any]:
        with Store(db_path(state)) as store:
            nodes = store.nodes()
        files: list[str] = []
        for path in _discover(root, state):
            try:
                _target(root, path)
            except HTTPException:
                continue
            files.append(path)
        return {
            "files": files,
            "nodes": [node.model_dump() for node in nodes if node.kind != "file"],
        }

    @app.get("/api/source")
    def source(
        path: str, start: int = Query(default=1, ge=1), end: int = Query(default=200, ge=1)
    ) -> dict[str, Any]:
        if end < start or end - start + 1 > MAX_LINES:
            raise HTTPException(status_code=400, detail="invalid line range")
        target = _target(root, path)
        try:
            with target.open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
        except OSError as exc:
            raise HTTPException(status_code=404, detail="cannot read file") from exc
        if len(data) > MAX_BYTES:
            raise HTTPException(status_code=413, detail="file exceeds the source size limit")
        if not text_blob(data):
            raise HTTPException(status_code=415, detail="binary or non-UTF-8 file")
        text = data.decode("utf-8")
        lines = text.splitlines()
        changed: list[int] = []
        with Store(db_path(state)) as store:
            last_run = store.latest_event("test.run.started")
            if last_run is not None:
                versions = [
                    (seq, sha)
                    for seq, name, sha in store.file_versions()
                    if name == path and seq <= last_run.seq
                ]
                if versions:
                    old = _read_blob(state, versions[-1][1])
                    if old is not None:
                        matcher = difflib.SequenceMatcher(a=old.splitlines(), b=lines)
                        for tag, _a, _b, first, last in matcher.get_opcodes():
                            if tag in {"insert", "replace"}:
                                changed.extend(range(first + 1, last + 1))
        return {
            "path": path,
            "start": start,
            "end": min(end, len(lines)),
            "total": len(lines),
            "lines": lines[start - 1 : end],
            "changed": [number for number in changed if start <= number <= end],
        }
