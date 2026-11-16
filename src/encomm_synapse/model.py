"""Immutable data model shared by store, indexer, server and UI."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

NodeKind = Literal["file", "class", "function", "method", "interface", "module", "type"]
EdgeKind = Literal["contains", "calls", "references", "http"]


class Node(BaseModel):
    """A file or definition in the static graph."""

    model_config = ConfigDict(frozen=True)

    id: str
    kind: NodeKind
    lang: str
    path: str
    name: str
    qualname: str
    start_line: int
    end_line: int


class NodeChange(BaseModel):
    """A node-level change between two indexing runs."""

    model_config = ConfigDict(frozen=True)

    id: str
    change: Literal["added", "removed", "modified"]
    kind: NodeKind
    path: str
    before_lines: tuple[int, int] | None = Field(default=None, exclude=True)
    after_lines: tuple[int, int] | None = Field(default=None, exclude=True)


class Edge(BaseModel):
    """A directed relationship between two nodes."""

    model_config = ConfigDict(frozen=True)

    src: str
    dst: str
    kind: EdgeKind
    confidence: float


class Event(BaseModel):
    """An append-only signal in the event log."""

    model_config = ConfigDict(frozen=True)

    seq: int
    ts: str
    type: str
    payload: dict[str, Any]


class IndexSummary(BaseModel):
    """Outcome of one indexer run, describing the whole stored graph."""

    model_config = ConfigDict(frozen=True)

    files: int
    nodes: int
    edges: int
    languages: dict[str, int]
    reparsed_files: int
    removed_files: int
    skipped_files: int
    missing_grammars: list[str]
    unresolved_refs: int
    builtin_refs: int = 0
    external_refs: int = 0
    duration_ms: int
