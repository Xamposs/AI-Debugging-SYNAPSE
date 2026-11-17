"""Aggregated, layered views of the stored graph for the map UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from encomm_synapse.analysis import suspect_scores
from encomm_synapse.model import Edge, Node
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store
from encomm_synapse.view.layout import layered_layout

ViewLevel = Literal["packages", "files", "symbols"]
LEVELS: tuple[str, ...] = ("packages", "files", "symbols")
SIGNAL_KINDS = frozenset({"calls", "references", "http"})
EVENT_LOOKBACK = 2000
ROOT_LABEL = "(root)"


def _in_scope(path: str, scope: str) -> bool:
    return not scope or path == scope or path.startswith(scope + "/")


def _group_of(path: str, depth: int) -> str:
    """Return the containing directory of ``path`` truncated to ``depth`` components."""
    parts = path.split("/")[:-1]
    return "/".join(parts[:depth]) or ROOT_LABEL


def _depth_for(nodes: list[Node], scope: str) -> int:
    """Pick the smallest package depth between 12 and 60 groups, if there is one."""
    base = 0 if not scope else len(scope.split("/"))
    best: tuple[int, int] | None = None
    for depth in range(base + 1, base + 7):
        count = len({_group_of(node.path, depth) for node in nodes})
        if 12 <= count <= 60:
            return depth
        if count <= 60 and (best is None or count > best[0]):
            best = (count, depth)
    return best[1] if best is not None else base + 1


def _package_labels(members: dict[str, list[Node]]) -> dict[str, str]:
    """Shorten each source tree independently while preserving full package IDs."""
    trees: dict[tuple[str, ...], list[list[str]]] = {}
    for member in members:
        if member == ROOT_LABEL:
            continue
        parts = member.split("/")
        source = next((i for i, part in enumerate(parts) if part == "src"), None)
        end = 0
        if source is not None:
            end = source + 1
            if parts[end : end + 1] in (["main"], ["test"]) and len(parts) > end + 1:
                end += 2
        trees.setdefault(tuple(parts[:end]), []).append(parts)
    labels: dict[str, str] = {ROOT_LABEL: ROOT_LABEL}
    for root, paths in trees.items():
        length = len(root)
        if len(paths) > 1:
            for components in zip(*(parts[length:] for parts in paths), strict=False):
                if len(set(components)) != 1:
                    break
                length += 1
        for parts in paths:
            labels["/".join(parts)] = "/".join(parts[length:]) or parts[-1]
    return labels


def _recent_changes(store: Store) -> dict[str, str]:
    """Return the latest ``node.changed`` time per node id, looking back 2 000 events."""
    start = max(0, store.latest_seq() - EVENT_LOOKBACK)
    changed: dict[str, str] = {}
    for event in store.events_since(start):
        if event.type != "node.changed":
            continue
        for change in event.payload.get("changes", []):
            node_id = change.get("id")
            if isinstance(node_id, str):
                changed[node_id] = event.ts
    return changed


def _boards(nodes: list[Node]) -> list[dict[str, Any]]:
    """One board per top-level directory of the whole repository."""
    files: dict[str, set[str]] = {}
    symbols: dict[str, int] = {}
    for node in nodes:
        parts = node.path.split("/")
        scope = parts[0] if len(parts) > 1 else ROOT_LABEL
        files.setdefault(scope, set()).add(node.path)
        if node.kind != "file":
            symbols[scope] = symbols.get(scope, 0) + 1
    boards: list[dict[str, Any]] = [
        {
            "scope": scope,
            "label": scope,
            "files": len(paths),
            "symbols": symbols.get(scope, 0),
        }
        for scope, paths in files.items()
    ]
    boards.sort(key=lambda board: (-board["symbols"], board["scope"]))
    return boards


def _degree(edges: list[Edge]) -> dict[str, int]:
    degree: dict[str, int] = {}
    for edge in edges:
        if edge.kind not in SIGNAL_KINDS:
            continue
        degree[edge.src] = degree.get(edge.src, 0) + 1
        degree[edge.dst] = degree.get(edge.dst, 0) + 1
    return degree


def _member_map(level: str, scoped: list[Node], depth: int | None) -> dict[str, str]:
    if level == "packages":
        assert depth is not None
        return {node.id: _group_of(node.path, depth) for node in scoped}
    if level == "files":
        return {node.id: node.path for node in scoped}
    return {node.id: node.id for node in scoped if node.kind != "file"}


def _count_links(
    edges: list[Edge], member_of: dict[str, str]
) -> tuple[dict[tuple[str, str], list[int]], dict[str, int], dict[str, int]]:
    counts: dict[tuple[str, str], list[int]] = {}
    external_in: dict[str, int] = {}
    external_out: dict[str, int] = {}
    for edge in edges:
        if edge.kind not in SIGNAL_KINDS:
            continue
        source = member_of.get(edge.src)
        target = member_of.get(edge.dst)
        if source is not None and target is not None:
            if source == target:
                continue
            bucket = counts.setdefault((source, target), [0, 0, 0, 0])
            bucket[0] += 1
            if edge.kind == "calls":
                bucket[1] += 1
            elif edge.kind == "references":
                bucket[2] += 1
            else:
                bucket[3] += 1
        elif source is not None:
            external_out[source] = external_out.get(source, 0) + 1
        elif target is not None:
            external_in[target] = external_in.get(target, 0) + 1
    return counts, external_in, external_out


def _compute(
    level: str,
    scope: str,
    nodes: list[Node],
    edges: list[Edge],
    changed: dict[str, str],
    scores: dict[str, float],
    seq: int,
) -> dict[str, Any]:
    scoped = [node for node in nodes if _in_scope(node.path, scope)]
    depth = _depth_for(scoped, scope) if level == "packages" else None
    member_of = _member_map(level, scoped, depth)
    by_id = {node.id: node for node in nodes}

    members: dict[str, list[Node]] = {}
    for node in scoped:
        member = member_of.get(node.id)
        if member is not None:
            members.setdefault(member, []).append(node)

    suspicion: dict[str, float] = {}
    for node in scoped:
        member = member_of.get(node.id)
        if member is None:
            continue
        score = scores.get(node.id, 0.0)
        if score > suspicion.get(member, 0.0):
            suspicion[member] = score

    counts, external_in, external_out = _count_links(edges, member_of)
    degree = _degree(edges)

    def size_of(member: str, group: list[Node]) -> int:
        if level == "symbols":
            return degree.get(by_id[member].id, 0)
        return sum(1 for node in group if node.kind != "file")

    layout = layered_layout(members, {pair: values[0] for pair, values in counts.items()})

    package_labels = _package_labels(members) if level == "packages" else {}

    out_nodes: list[dict[str, Any]] = []
    for member in sorted(members):
        group = members[member]
        placement = layout.placements[member]
        symbols = sum(1 for node in group if node.kind != "file")
        size = size_of(member, group)
        if level == "packages":
            label = package_labels[member]
            kind, files = "package", len({node.path for node in group})
        elif level == "files":
            label, kind, files = member.rsplit("/", 1)[-1], "file", 1
        else:
            node = by_id[member]
            label, kind, files = node.qualname, node.kind, 0
        times = [changed[node.id] for node in group if node.id in changed]
        out_nodes.append(
            {
                "id": member,
                "label": label,
                "kind": kind,
                "files": files,
                "symbols": 0 if level == "symbols" else symbols,
                "size": size,
                "layer": placement.layer,
                "sub": placement.sub,
                "x": placement.x,
                "external_in": external_in.get(member, 0),
                "external_out": external_out.get(member, 0),
                "changed_at": max(times) if times else None,
                "suspicion": suspicion.get(member, 0.0),
            }
        )
    out_nodes.sort(key=lambda node: (node["layer"], node["sub"], node["id"]))

    out_links: list[dict[str, Any]] = [
        {
            "source": source,
            "target": target,
            "weight": values[0],
            "calls": values[1],
            "references": values[2],
            "http": values[3],
        }
        for (source, target), values in counts.items()
    ]
    out_links.sort(key=lambda link: (-link["weight"], link["source"], link["target"]))

    return {
        "level": level,
        "scope": scope,
        "depth": depth,
        "layers": layout.layers,
        "unconnected_layer": layout.unconnected_layer,
        "nodes": out_nodes,
        "links": out_links,
        "boards": _boards(nodes),
        "seq": seq,
    }


_CACHE: dict[tuple[str, str, str], tuple[int, int, dict[str, Any]]] = {}


def clear_cache() -> None:
    """Drop every cached view (used by tests)."""
    _CACHE.clear()


def build_view(state_dir: Path, level: str, scope: str = "") -> dict[str, Any]:
    """Build (or reuse) the aggregated view for ``level`` and ``scope``."""
    if level not in LEVELS:
        raise ValueError(f"unknown view level: {level}")
    cleaned = scope.strip("/")
    db = db_path(state_dir)
    key = (str(db.resolve()), level, cleaned)
    with Store(db) as store:
        indexed = store.latest_event("graph.indexed")
        index_seq = indexed.seq if indexed is not None else 0
        updated = store.latest_event("suspicion.updated")
        suspect_seq = updated.seq if updated is not None else 0
        seq = store.latest_seq()
        cached = _CACHE.get(key)
        if cached is not None and cached[0] == index_seq and cached[1] == suspect_seq:
            cached[2]["seq"] = seq
            return cached[2]
        view = _compute(
            level,
            cleaned,
            store.nodes(),
            store.edges(),
            _recent_changes(store),
            suspect_scores(state_dir),
            seq,
        )
        _CACHE[key] = (index_seq, suspect_seq, view)
        return view
