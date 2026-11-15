"""Resolve Python references using persisted imports and lexical class parents."""

from __future__ import annotations

import builtins
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from encomm_synapse.model import Edge, Node
from encomm_synapse.store import ImportRecord, RefRecord, Store

ModuleStatus = Literal["found", "missing", "ambiguous"]
BUILTINS = frozenset(dir(builtins))


@dataclass(frozen=True)
class Binding:
    kind: Literal["module", "symbol"]
    module: str | None
    name: str | None
    status: ModuleStatus


class ModuleIndex:
    """Resolve relative paths and shortest unambiguous absolute module suffixes."""

    def __init__(self, files: set[str]) -> None:
        self.files = files
        self.names: dict[str, list[str]] = defaultdict(list)
        for path in sorted(files):
            parts = list(PurePosixPath(path).with_suffix("").parts)
            if parts and parts[-1] == "__init__":
                parts.pop()
            for index in range(len(parts)):
                self.names[".".join(parts[index:])].append(path)

    def resolve(self, source: str, name: str) -> tuple[str | None, ModuleStatus]:
        if name.startswith("."):
            dots = len(name) - len(name.lstrip("."))
            parts = list(PurePosixPath(source).parts[:-1])
            if dots - 1 > len(parts):
                return None, "missing"
            if dots > 1:
                parts = parts[: -(dots - 1)]
            tail = name[dots:]
            if tail:
                parts.extend(tail.split("."))
            base = "/".join(parts)
            candidates = ([base + ".py"] if base else []) + [
                f"{base}/__init__.py" if base else "__init__.py"
            ]
            for path in candidates:
                if path in self.files:
                    return path, "found"
            return None, "missing"
        candidates = self.names.get(name, [])
        if not candidates:
            return None, "missing"
        shortest = min(len(PurePosixPath(path).parts) for path in candidates)
        best = [path for path in candidates if len(PurePosixPath(path).parts) == shortest]
        return (best[0], "found") if len(best) == 1 else (None, "ambiguous")

    def binding(self, item: ImportRecord) -> Binding:
        if item.form == "module":
            module, status = self.resolve(item.path, item.module_spec)
            return Binding("module", module, None, status)
        assert item.name is not None
        separator = "" if item.module_spec.endswith(".") else "."
        submodule, status = self.resolve(item.path, item.module_spec + separator + item.name)
        if status == "found" or status == "ambiguous":
            return Binding("module", submodule, None, status)
        module, status = self.resolve(item.path, item.module_spec)
        return Binding("symbol", module, item.name, status)


def resolve_references(store: Store) -> tuple[int, int, int]:
    """Recompute call edges and return unresolved, builtin and external reference counts."""
    nodes = store.nodes()
    by_id = {node.id: node for node in nodes}
    files = {record.path: record.lang for record in store.files()}
    modules = ModuleIndex({path for path in files if path.endswith(".py")})
    bindings = {(item.path, item.alias): modules.binding(item) for item in store.imports()}
    store.set_import_resolutions(
        (binding.kind, binding.module, path, alias) for (path, alias), binding in bindings.items()
    )
    by_file: dict[tuple[str, str], list[Node]] = defaultdict(list)
    by_name: dict[str, list[Node]] = defaultdict(list)
    top_level: dict[tuple[str, str], list[Node]] = defaultdict(list)
    parents = {edge.dst: edge.src for edge in store.edges() if edge.kind == "contains"}
    for node in nodes:
        if node.kind not in {"function", "method", "class"}:
            continue
        by_file[node.path, node.name].append(node)
        by_name[node.name].append(node)
        if node.kind in {"function", "class"} and parents.get(node.id) == node.path:
            top_level[node.path, node.name].append(node)

    def choose(ref: RefRecord) -> tuple[str | None, float, str]:
        same = by_file.get((ref.path, ref.name), [])
        candidates = by_name.get(ref.name, [])
        if files.get(ref.path) != "python":
            if len(same) == 1:
                return same[0].id, 0.9, "resolved"
            if len(same) > 1:
                return None, 0, "unresolved"
            return (
                (candidates[0].id, 0.6, "resolved")
                if len(candidates) == 1
                else (None, 0, "unresolved")
            )

        if ref.receiver is None:
            if len(same) == 1:
                return same[0].id, 0.9, "resolved"
            if len(same) > 1:
                return None, 0, "unresolved"
            binding = bindings.get((ref.path, ref.name))
            if binding is not None and binding.kind == "symbol":
                if binding.status == "ambiguous":
                    return None, 0, "unresolved"
                if binding.module is None:
                    return None, 0, "external"
                matches = top_level.get((binding.module, binding.name or ""), [])
                return (
                    (matches[0].id, 0.95, "resolved")
                    if len(matches) == 1
                    else (None, 0, "unresolved")
                )
            if ref.name in BUILTINS:
                return None, 0, "builtin"
            functions = [node for node in candidates if node.kind in {"function", "class"}]
            return (
                (functions[0].id, 0.6, "resolved")
                if len(functions) == 1
                else (None, 0, "unresolved")
            )

        if ref.receiver in {"self", "cls"}:
            parent: str | None = ref.src_id
            while parent is not None:
                node = by_id.get(parent)
                if node is not None and node.kind == "class":
                    methods = [
                        candidate
                        for candidate in same
                        if candidate.kind == "method"
                        and candidate.qualname == f"{node.qualname}.{ref.name}"
                    ]
                    if len(methods) == 1:
                        return methods[0].id, 0.9, "resolved"
                    break
                parent = parents.get(parent)
        binding = bindings.get((ref.path, ref.receiver))
        if binding is not None and binding.kind == "module":
            if binding.status == "ambiguous":
                return None, 0, "unresolved"
            if binding.module is None:
                return None, 0, "external"
            matches = top_level.get((binding.module, ref.name), [])
            return (
                (matches[0].id, 0.95, "resolved") if len(matches) == 1 else (None, 0, "unresolved")
            )
        methods = [node for node in candidates if node.kind == "method"]
        return (methods[0].id, 0.6, "resolved") if len(methods) == 1 else (None, 0, "unresolved")

    counts = {"unresolved": 0, "builtin": 0, "external": 0}
    resolved: list[Edge] = []
    for ref in store.refs():
        dst, confidence, outcome = choose(ref)
        if dst is None:
            counts[outcome] += 1
        else:
            resolved.append(
                Edge(src=ref.src_id, dst=dst, kind=ref.edge_kind, confidence=confidence)
            )
    store.clear_call_edges()
    store.add_edges(resolved)
    store.commit()
    return counts["unresolved"], counts["builtin"], counts["external"]
