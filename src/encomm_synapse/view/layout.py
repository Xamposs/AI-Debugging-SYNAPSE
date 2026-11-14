"""Layered graph layout: deterministic positions, no physics."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

MAX_ROW = 40
SWEEPS = 8


@dataclass(frozen=True)
class Placement:
    """Where one node goes: layer, sub-row and horizontal slot."""

    layer: int
    sub: int
    x: float


@dataclass(frozen=True)
class LayeredLayout:
    """Layered positions for every node handed to :func:`layered_layout`."""

    placements: dict[str, Placement]
    layers: int
    unconnected_layer: int | None


def _eades_order(nodes: list[str], edges: Mapping[tuple[str, str], int]) -> list[str]:
    """Weighted greedy feedback-arc-set ordering (Eades, Lin and Smyth)."""
    out_w: dict[str, dict[str, int]] = {node: {} for node in nodes}
    in_w: dict[str, dict[str, int]] = {node: {} for node in nodes}
    for (source, target), weight in edges.items():
        out_w[source][target] = out_w[source].get(target, 0) + weight
        in_w[target][source] = in_w[target].get(source, 0) + weight

    alive = set(nodes)
    left: list[str] = []
    right: list[str] = []

    def remove(node: str) -> None:
        alive.discard(node)
        for target in out_w[node]:
            in_w[target].pop(node, None)
        for source in in_w[node]:
            out_w[source].pop(node, None)

    while alive:
        changed = True
        while changed:
            changed = False
            for node in sorted(alive):
                if not out_w[node]:
                    right.append(node)
                    remove(node)
                    changed = True
            for node in sorted(alive):
                if not in_w[node]:
                    left.append(node)
                    remove(node)
                    changed = True
        if alive:
            chosen = max(
                sorted(alive),
                key=lambda node: sum(out_w[node].values()) - sum(in_w[node].values()),
            )
            left.append(chosen)
            remove(chosen)
    return left + right[::-1]


def _assign_layers(order: list[str], edges: Mapping[tuple[str, str], int]) -> dict[str, int]:
    """Longest path over forward edges; back edges are ignored."""
    rank = {node: index for index, node in enumerate(order)}
    forward: dict[str, list[str]] = {node: [] for node in order}
    for source, target in edges:
        if rank[source] < rank[target]:
            forward[source].append(target)
    layer = {node: 0 for node in order}
    for node in order:
        for target in forward[node]:
            layer[target] = max(layer[target], layer[node] + 1)
    return layer


def _barycenter_rows(
    order: list[str], layer: Mapping[str, int], edges: Mapping[tuple[str, str], int]
) -> dict[int, list[str]]:
    """Sort every layer by the mean normalised position of its neighbours."""
    rows: dict[int, list[str]] = {}
    for node in order:
        rows.setdefault(layer[node], []).append(node)
    neighbours: dict[str, set[str]] = {node: set() for node in order}
    for source, target in edges:
        neighbours[source].add(target)
        neighbours[target].add(source)
    position = {node: index for row in rows.values() for index, node in enumerate(row)}

    def barycenter(node: str, row: int) -> float:
        values = [
            position[other] / max(1, len(rows[layer[other]]) - 1)
            for other in neighbours[node]
            if layer[other] != row
        ]
        if values:
            return sum(values) / len(values)
        return position[node] / max(1, len(rows[row]) - 1)

    for sweep in range(SWEEPS):
        order_of_layers = sorted(rows, reverse=sweep % 2 == 1)
        for row in order_of_layers:
            keys = {node: (barycenter(node, row), node) for node in rows[row]}
            rows[row].sort(key=keys.__getitem__)
            for index, node in enumerate(rows[row]):
                position[node] = index
    return rows


def layered_layout(
    nodes: Iterable[str], weights: Mapping[tuple[str, str], int], max_row: int = MAX_ROW
) -> LayeredLayout:
    """Lay out ``nodes`` from weighted edges; unconnected nodes form one extra band."""
    known = set(nodes)
    edges = {
        (source, target): weight
        for (source, target), weight in weights.items()
        if weight > 0 and source != target and source in known and target in known
    }
    connected = sorted({node for edge in edges for node in edge})
    connected_set = set(connected)
    unconnected = sorted(node for node in known if node not in connected_set)

    order = _eades_order(connected, edges)
    layer = _assign_layers(order, edges)
    rows = _barycenter_rows(order, layer, edges)
    connected_layers = max(layer.values()) + 1 if layer else 0

    placements: dict[str, Placement] = {}
    width = max(1, max_row)
    for index in sorted(rows):
        row = rows[index]
        for start in range(0, len(row), width):
            chunk = row[start : start + width]
            sub = start // width
            for position, node in enumerate(chunk):
                placements[node] = Placement(layer=index, sub=sub, x=(position + 0.5) / len(chunk))

    unconnected_layer: int | None = None
    if unconnected:
        unconnected_layer = connected_layers
        for position, node in enumerate(unconnected):
            placements[node] = Placement(
                layer=unconnected_layer, sub=0, x=(position + 0.5) / len(unconnected)
            )

    return LayeredLayout(
        placements=placements,
        layers=connected_layers,
        unconnected_layer=unconnected_layer,
    )
