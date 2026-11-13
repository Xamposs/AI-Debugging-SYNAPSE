"""Immutable data model shared by store, indexer, server and UI."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    # Static type checkers see the runtime kinds as plain ``str`` so that callers can
    # aggregate them into ``dict[str, tuple[str, ...]]`` structures (databases and the
    # acceptance test). Pydantic still validates the exact literals at runtime.
    NodeKind = str
    EdgeKind = str
else:
    NodeKind = Literal["file", "class", "function", "method", "interface", "module", "type"]
    EdgeKind = Literal["contains", "calls", "references"]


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
    duration_ms: int
