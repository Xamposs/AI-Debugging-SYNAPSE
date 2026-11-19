"""Indexer: discovery, tree-sitter parsing, nodes, edges and the event log."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import tree_sitter as ts

from encomm_synapse import jobs, proc
from encomm_synapse.graph import languages
from encomm_synapse.graph.python_resolve import resolve_references
from encomm_synapse.model import Edge, EdgeKind, IndexSummary, Node, NodeChange, NodeKind
from encomm_synapse.paths import db_path
from encomm_synapse.store import FileRecord, ImportRecord, RefRecord, Store

SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        "target",
        ".idea",
        ".vscode",
    }
)

RESOLVABLE_KINDS: frozenset[str] = frozenset({"function", "method", "class"})
DATA_LANGUAGES = frozenset(
    {
        "css",
        "csv",
        "diff",
        "html",
        "json",
        "markdown",
        "toml",
        "vimdoc",
        "yaml",
        "xml",
        "ini",
        "properties",
        "requirements",
        "bibtex",
        "rst",
    }
)


@dataclass(frozen=True)
class _Definition:
    start_byte: int
    end_byte: int
    kind: NodeKind
    name: str
    start_line: int
    end_line: int
    parent: _Definition | None
    qualname: str
    id: str


def _node_text(node: ts.Node) -> str:
    return (node.text or b"").decode("utf-8", "replace")


def _line_count(data: bytes) -> int:
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _git_candidates(root: Path, state: Path | None = None) -> list[str] | None:
    """Return git-tracked and untracked-but-not-ignored paths, or None to fall back."""
    try:
        command = ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"]
        if state is None:
            check = proc.run(command, capture_output=True, check=False)
        else:
            check = jobs.run(command, state, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if check.returncode != 0 or check.stdout.strip() != b"true":
        return None
    try:
        command = [
            "git",
            "-C",
            str(root),
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ]
        if state is None:
            listing = proc.run(command, capture_output=True, check=False)
        else:
            listing = jobs.run(command, state, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if listing.returncode != 0:
        return None
    return [os.fsdecode(entry) for entry in listing.stdout.split(b"\0") if entry]


def _walk_candidates(root: Path) -> list[str]:
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        base = Path(dirpath)
        for filename in sorted(filenames):
            full = base / filename
            if full.is_file():
                found.append(full.relative_to(root).as_posix())
    return found


def _discover(root: Path, state: Path | None = None) -> list[str]:
    candidates = _git_candidates(root, state)
    if candidates is None:
        candidates = _walk_candidates(root)
    normalized = {rel.replace("\\", "/") for rel in candidates}
    return sorted(normalized)


def _innermost(definitions: list[_Definition], byte: int) -> _Definition | None:
    best: _Definition | None = None
    for definition in definitions:
        if not definition.start_byte <= byte < definition.end_byte:
            continue
        if best is None:
            best = definition
            continue
        if (definition.start_byte, -definition.end_byte) > (best.start_byte, -best.end_byte):
            best = definition
    return best


def _analyze(
    rel: str, lang: str, data: bytes, plan: languages.LanguagePlan
) -> tuple[list[Node], list[Edge], list[RefRecord], dict[str, str], list[ImportRecord]]:
    """Parse one file into its nodes, edges, raw references and body hashes."""
    tree = plan.parser.parse(data)
    root = tree.root_node

    file_hash = hashlib.sha256(data).hexdigest()
    hashes: dict[str, str] = {}
    nodes: list[Node] = [
        Node(
            id=rel,
            kind="file",
            lang=lang,
            path=rel,
            name=PurePosixPath(rel).name,
            qualname="",
            start_line=1,
            end_line=max(1, _line_count(data)),
        )
    ]
    hashes[rel] = file_hash
    edges: list[Edge] = []

    raw: dict[tuple[int, int], tuple[int, NodeKind, ts.Node, str]] = {}
    for _pattern_index, captures in ts.QueryCursor(plan.query).matches(root):
        name_nodes = captures.get("name", [])
        if not name_nodes:
            continue
        name = _node_text(name_nodes[0])
        if not name:
            continue
        for capture, captured in captures.items():
            if not capture.startswith("definition."):
                continue
            kind = languages.DEFINITION_KINDS.get(capture[len("definition.") :])
            if kind is None:
                continue
            priority = languages.DEFINITION_PRIORITY[kind]
            for node in captured:
                key = (node.start_byte, node.end_byte)
                existing = raw.get(key)
                if existing is None or priority < existing[0]:
                    raw[key] = (priority, kind, node, name)

    ordered = sorted(raw.items(), key=lambda item: (item[0][0], -item[0][1]))
    definitions: list[_Definition] = []
    taken: dict[str, int] = {}
    for (_start_byte, _end_byte), (_priority, raw_kind, node, name) in ordered:
        parent: _Definition | None = None
        for candidate in reversed(definitions):
            identical = (
                candidate.start_byte == node.start_byte and candidate.end_byte == node.end_byte
            )
            if identical:
                continue
            if candidate.start_byte <= node.start_byte and node.end_byte <= candidate.end_byte:
                parent = candidate
                break

        kind = raw_kind
        if kind == "function" and parent is not None and parent.kind == "class":
            kind = "method"
        qualname = f"{parent.qualname}.{name}" if parent is not None else name
        base_id = f"{rel}::{qualname}"
        occurrences = taken.get(base_id, 0) + 1
        taken[base_id] = occurrences
        node_id = base_id if occurrences == 1 else f"{base_id}#{occurrences}"

        definition = _Definition(
            start_byte=node.start_byte,
            end_byte=node.end_byte,
            kind=kind,
            name=name,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            parent=parent,
            qualname=qualname,
            id=node_id,
        )
        definitions.append(definition)
        hashes[definition.id] = hashlib.sha256(
            data[definition.start_byte : definition.end_byte]
        ).hexdigest()
        nodes.append(
            Node(
                id=definition.id,
                kind=definition.kind,
                lang=lang,
                path=rel,
                name=definition.name,
                qualname=definition.qualname,
                start_line=definition.start_line,
                end_line=definition.end_line,
            )
        )
        edges.append(
            Edge(
                src=parent.id if parent is not None else rel,
                dst=definition.id,
                kind="contains",
                confidence=1.0,
            )
        )

    refs: dict[tuple[int, str, EdgeKind], RefRecord] = {}
    for _pattern_index, captures in ts.QueryCursor(plan.query).matches(root):
        name_nodes = captures.get("name", [])
        if not name_nodes:
            continue
        for capture, edge_kind in languages.REFERENCE_KINDS.items():
            if capture not in captures:
                continue
            for name_node in name_nodes:
                name = _node_text(name_node)
                if not name:
                    continue
                ref_key = (name_node.start_byte, name, edge_kind)
                if ref_key in refs:
                    continue
                source = _innermost(definitions, name_node.start_byte)
                receiver: str | None = None
                if lang == "python" and capture == "reference.call":
                    call = captures[capture][0]
                    function = call.child_by_field_name("function")
                    if function is not None and function.type == "attribute":
                        obj = function.child_by_field_name("object")
                        receiver = (
                            _node_text(obj)
                            if obj is not None and obj.type == "identifier"
                            else "<expr>"
                        )
                refs[ref_key] = RefRecord(
                    path=rel,
                    src_id=source.id if source is not None else rel,
                    name=name,
                    edge_kind=edge_kind,
                    start_byte=name_node.start_byte,
                    receiver=receiver,
                )

    imports: list[ImportRecord] = []
    if plan.import_query is not None:
        for _pattern, captures in ts.QueryCursor(plan.import_query).matches(root):
            if "import.module" in captures:
                module = _node_text(captures["import.module"][0])
                alias_node = captures.get("import.alias")
                alias = _node_text(alias_node[0]) if alias_node else module.split(".")[0]
                imports.append(
                    ImportRecord(rel, alias, "module", module if alias_node else alias, None)
                )
            else:
                module = _node_text(captures["from.module"][0])
                name = _node_text(captures["from.name"][0])
                alias_node = captures.get("from.alias")
                alias = _node_text(alias_node[0]) if alias_node else name
                imports.append(ImportRecord(rel, alias, "from", module, name))
    return nodes, edges, list(refs.values()), hashes, imports


def _group_by_path(nodes: list[Node], paths: set[str]) -> dict[str, list[Node]]:
    """Group the nodes that belong to ``paths`` by their file path."""
    grouped: dict[str, list[Node]] = {}
    for node in nodes:
        if node.path in paths:
            grouped.setdefault(node.path, []).append(node)
    return grouped


def _has_dirty_descendant(node: Node, qualnames: dict[str, str], dirty: set[str]) -> bool:
    """Return True when another dirty node of the same file descends from ``node``."""
    if node.kind == "file":
        return any(other != node.id for other in dirty)
    prefix = node.qualname + "."
    return any(other != node.id and qualnames.get(other, "").startswith(prefix) for other in dirty)


def _classify_changes(
    paths: set[str],
    before_nodes: list[Node],
    before_hashes: dict[str, str],
    after_nodes: list[Node],
    after_hashes: dict[str, str],
) -> list[NodeChange]:
    """Compare the nodes of the changed files across two indexing runs."""
    before_by_path = _group_by_path(before_nodes, paths)
    after_by_path = _group_by_path(after_nodes, paths)
    changes: list[NodeChange] = []
    for path in sorted(paths):
        before = {node.id: node for node in before_by_path.get(path, [])}
        after = {node.id: node for node in after_by_path.get(path, [])}
        added = set(after) - set(before)
        removed = set(before) - set(after)
        modified = {
            node_id
            for node_id in before.keys() & after.keys()
            if before_hashes.get(node_id) != after_hashes.get(node_id)
        }
        dirty = added | removed | modified
        qualnames = {node_id: node.qualname for node_id, node in before.items()}
        qualnames.update({node_id: node.qualname for node_id, node in after.items()})
        for node_id in sorted(added):
            changes.append(
                NodeChange(
                    id=node_id,
                    change="added",
                    kind=after[node_id].kind,
                    path=path,
                    after_lines=(after[node_id].start_line, after[node_id].end_line),
                )
            )
        for node_id in sorted(removed):
            changes.append(
                NodeChange(
                    id=node_id,
                    change="removed",
                    kind=before[node_id].kind,
                    path=path,
                    before_lines=(before[node_id].start_line, before[node_id].end_line),
                )
            )
        for node_id in sorted(modified):
            node = after[node_id]
            if _has_dirty_descendant(node, qualnames, dirty):
                continue
            changes.append(
                NodeChange(
                    id=node_id,
                    change="modified",
                    kind=node.kind,
                    path=path,
                    before_lines=(before[node_id].start_line, before[node_id].end_line),
                    after_lines=(node.start_line, node.end_line),
                )
            )
    changes.sort(key=lambda change: (change.id, change.change))
    return changes


class Indexer:
    """Builds the static graph of ``root`` into the SQLite store in ``state_dir``."""

    def __init__(self, root: Path, state_dir: Path, lock_timeout: float = 30.0) -> None:
        self.root = root
        self.state_dir = state_dir
        self.lock_timeout = lock_timeout
        self.last_index_seq: int | None = None
        self.was_cold = False
        self.on_indexed: Callable[[list[NodeChange], int | None], None] | None = None

    def index(self) -> IndexSummary:
        """Index ``root`` and return the summary; emits only ``graph.indexed``."""
        summary, _changes = self.index_with_changes()
        return summary

    def index_files(self, paths: list[str]) -> None:
        """Re-index only the named relative paths in an already populated work state."""
        registry = languages.LanguageRegistry()
        with Store(db_path(self.state_dir)) as store:
            existing = {record.path for record in store.files()}
            for rel in sorted(set(paths)):
                pure = PurePosixPath(rel)
                path = (self.root / rel).resolve()
                if (
                    pure.is_absolute()
                    or ".." in pure.parts
                    or not path.is_relative_to(self.root.resolve())
                ):
                    raise ValueError("index path escapes root")
                if not path.is_file():
                    if rel in existing:
                        store.remove_file(rel)
                    continue
                data = path.read_bytes()
                lang = languages.detect_language(str(path))
                plan = registry.plan(lang, len(data)) if lang else None
                if lang is None or plan is None:
                    if rel in existing:
                        store.remove_file(rel)
                    continue
                nodes, contains, refs, hashes, imports = _analyze(rel, lang, data, plan)
                store.replace_file(
                    FileRecord(
                        path=rel,
                        lang=lang,
                        sha256=hashlib.sha256(data).hexdigest(),
                        size=len(data),
                        line_count=_line_count(data),
                    ),
                    nodes,
                    contains,
                    refs,
                    hashes,
                    imports,
                )
            resolve_references(store)
            from encomm_synapse.graph.http_links import rebuild

            rebuild(self.root, store, set(paths))

    def index_with_changes(self) -> tuple[IndexSummary, list[NodeChange]]:
        """Index ``root`` and return the summary plus node-level changes."""
        if self.state_dir.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("index state directory must be outside the target")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.state_dir / "index-lock.db", timeout=self.lock_timeout)
        try:
            connection.execute("BEGIN IMMEDIATE")
            summary, changes = self._index_with_changes()
            if self.on_indexed is not None:
                self.on_indexed(changes, self.last_index_seq)
            return summary, changes
        finally:
            connection.close()

    def _index_with_changes(self) -> tuple[IndexSummary, list[NodeChange]]:
        from encomm_synapse.live.snapshots import prune_blobs, save_versions, text_blob

        started = time.perf_counter()
        with Store(db_path(self.state_dir)) as store:
            self.was_cold = store.count_nodes() == 0
            existing = {record.path: record for record in store.files()}
            versions = {path: sha for _, path, sha in store.file_versions()}
            snapshot_contents: dict[str, bytes | None] = {}
            candidates = _discover(self.root, self.state_dir)
            registry = languages.LanguageRegistry()

            reparsed_files = 0
            removed_files = 0
            skipped_files = 0
            missing_counts: Counter[str] = Counter()
            changed: set[str] = set()
            seen: set[str] = set()

            before_nodes: list[Node] | None = None
            before_hashes: dict[str, str] | None = None

            def snapshot() -> None:
                nonlocal before_nodes, before_hashes
                if before_nodes is None:
                    before_nodes = store.nodes()
                    before_hashes = store.node_hashes()

            for rel in candidates:
                seen.add(rel)
                path = self.root / rel
                try:
                    data = path.read_bytes()
                except OSError:
                    skipped_files += 1
                    if rel in existing:
                        snapshot()
                        store.remove_file(rel)
                        existing.pop(rel)
                        removed_files += 1
                        changed.add(rel)
                        if not path.exists():
                            snapshot_contents[rel] = None
                    continue

                digest = hashlib.sha256(data).hexdigest()
                if text_blob(data) and (rel not in versions or versions[rel] != digest):
                    snapshot_contents[rel] = data

                lang = languages.detect_language(str(path))
                plan = registry.plan(lang, len(data)) if lang is not None else None
                if lang is None or plan is None:
                    if (
                        lang is not None
                        and lang not in DATA_LANGUAGES
                        and len(data) <= languages.MAX_FILE_BYTES
                        and lang in registry.missing_grammars
                    ):
                        missing_counts[lang] += 1
                    skipped_files += 1
                    if rel in existing:
                        snapshot()
                        store.remove_file(rel)
                        existing.pop(rel)
                        removed_files += 1
                        changed.add(rel)
                    continue

                record = existing.get(rel)
                if record is not None and record.sha256 == digest:
                    continue

                nodes, contains, refs, hashes, imports = _analyze(rel, lang, data, plan)
                snapshot()
                store.replace_file(
                    FileRecord(
                        path=rel,
                        lang=lang,
                        sha256=digest,
                        size=len(data),
                        line_count=_line_count(data),
                    ),
                    nodes,
                    contains,
                    refs,
                    hashes,
                    imports,
                )
                reparsed_files += 1
                changed.add(rel)

            for rel in sorted(existing):
                if rel in seen:
                    continue
                snapshot()
                store.remove_file(rel)
                removed_files += 1
                changed.add(rel)
                snapshot_contents[rel] = None

            for rel, sha in versions.items():
                if sha is not None and rel not in seen:
                    snapshot_contents[rel] = None

            changes: list[NodeChange] = []
            if before_nodes is not None and before_hashes is not None:
                changes = _classify_changes(
                    changed,
                    before_nodes,
                    before_hashes,
                    store.nodes(),
                    store.node_hashes(),
                )

            unresolved_refs, builtin_refs, external_refs = resolve_references(store)
            from encomm_synapse.graph.http_links import rebuild

            rebuild(self.root, store, changed)
            summary = IndexSummary(
                files=store.count_files(),
                nodes=store.count_nodes(),
                edges=store.count_edges(),
                languages=store.language_counts(),
                reparsed_files=reparsed_files,
                removed_files=removed_files,
                skipped_files=skipped_files,
                missing_grammars=registry.missing_grammars,
                unresolved_refs=unresolved_refs,
                builtin_refs=builtin_refs,
                external_refs=external_refs,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            payload: dict[str, object] = summary.model_dump()
            payload["missing_grammars"] = [
                {"language": lang, "files": count} for lang, count in sorted(missing_counts.items())
            ]
            payload["changed_files"] = sorted(changed)
            event = store.append_event("graph.indexed", payload)
            save_versions(self.state_dir, store, event.seq, snapshot_contents)
            self.last_index_seq = event.seq

        prune_blobs(self.state_dir)

        return summary, changes
