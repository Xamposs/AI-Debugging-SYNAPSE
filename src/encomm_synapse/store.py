"""SQLite persistence: graph tables and the append-only event log."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Self, cast

from encomm_synapse.model import Edge, EdgeKind, Event, Node, NodeKind

SCHEMA_VERSION = "5"
STORE_TIMEOUT: ContextVar[float] = ContextVar("store_timeout", default=5.0)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    lang TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    line_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    lang TEXT NOT NULL,
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    qualname TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS nodes_path ON nodes(path);
CREATE INDEX IF NOT EXISTS nodes_name ON nodes(name);

CREATE TABLE IF NOT EXISTS refs (
    path TEXT NOT NULL,
    src_id TEXT NOT NULL,
    name TEXT NOT NULL,
    edge_kind TEXT NOT NULL,
    start_byte INTEGER NOT NULL,
    receiver TEXT
);

CREATE INDEX IF NOT EXISTS refs_path ON refs(path);
CREATE INDEX IF NOT EXISTS refs_name ON refs(name);

CREATE TABLE IF NOT EXISTS imports (
    path TEXT NOT NULL,
    alias TEXT NOT NULL,
    kind TEXT NOT NULL,
    form TEXT NOT NULL,
    module_spec TEXT NOT NULL,
    module_file TEXT,
    name TEXT,
    PRIMARY KEY (path, alias)
);

CREATE TABLE IF NOT EXISTS node_hashes (
    id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edges (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    kind TEXT NOT NULL,
    confidence REAL NOT NULL,
    PRIMARY KEY (src, dst, kind)
);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    type TEXT NOT NULL,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS test_coverage (
    test_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    PRIMARY KEY (test_id, node_id)
);

CREATE INDEX IF NOT EXISTS test_coverage_node ON test_coverage(node_id);

CREATE TABLE IF NOT EXISTS test_status (
    test_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    run_id TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS file_versions (
    seq INTEGER NOT NULL,
    path TEXT NOT NULL,
    blob_sha TEXT,
    PRIMARY KEY (seq, path)
);
CREATE INDEX IF NOT EXISTS file_versions_path ON file_versions(path, seq);

CREATE TABLE IF NOT EXISTS test_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seq INTEGER NOT NULL,
    test_id TEXT NOT NULL,
    status TEXT NOT NULL,
    run_id TEXT NOT NULL,
    detail TEXT,
    rerun INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS test_history_test ON test_history(test_id, id);

CREATE TABLE IF NOT EXISTS diagnostics (
    run_seq INTEGER NOT NULL,
    checker TEXT NOT NULL,
    path TEXT NOT NULL,
    line INTEGER NOT NULL,
    col INTEGER,
    severity TEXT NOT NULL,
    code TEXT,
    message TEXT NOT NULL,
    node_id TEXT
);
CREATE INDEX IF NOT EXISTS diagnostics_checker ON diagnostics(checker, run_seq);

CREATE TABLE IF NOT EXISTS http_facts (
    path TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_errors (
    signature TEXT PRIMARY KEY,
    first_seq INTEGER NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    last_event_at TEXT NOT NULL,
    occurrences INTEGER NOT NULL,
    payload TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class FileRecord:
    """Stored file metadata used for incremental re-indexing."""

    path: str
    lang: str
    sha256: str
    size: int
    line_count: int


@dataclass(frozen=True)
class RefRecord:
    """An unresolved-at-parse-time name reference from a file."""

    path: str
    src_id: str
    name: str
    edge_kind: EdgeKind
    start_byte: int
    receiver: str | None = None


@dataclass(frozen=True)
class ImportRecord:
    """One Python binding and the module spelling used to resolve it."""

    path: str
    alias: str
    form: str
    module_spec: str
    name: str | None


class Store:
    """Context-managed SQLite store; the connection is closed on exit."""

    def __init__(self, db: Path, *, timeout: float | None = None) -> None:
        self.db = db
        self.timeout = STORE_TIMEOUT.get() if timeout is None else timeout
        self._conn: sqlite3.Connection | None = None

    def __enter__(self) -> Self:
        self.db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db, timeout=self.timeout)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is None or row["value"] != SCHEMA_VERSION:
            # Schema creation and its version marker must be serialized across processes.
            lock = sqlite3.connect(
                self.db.with_name(self.db.name + ".schema-lock"), timeout=self.timeout
            )
            try:
                lock.execute("BEGIN IMMEDIATE")
                if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                    conn.execute("PRAGMA journal_mode=WAL")
                self._prepare_schema(conn)
                conn.commit()
            finally:
                lock.close()
        else:
            if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
        self._conn = conn
        return self

    @staticmethod
    def _prepare_schema(conn: sqlite3.Connection) -> None:
        """Create the schema, rebuilding the cache when its version differs."""
        version: str | None = None
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            version = row["value"]
        if version != SCHEMA_VERSION:
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            for table in tables:
                if table["name"] != "events":
                    conn.execute(f'DROP TABLE IF EXISTS "{table["name"]}"')
            conn.executescript(SCHEMA)
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                (SCHEMA_VERSION,),
            )
        else:
            conn.executescript(SCHEMA)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Store is not open")
        return self._conn

    # -- graph reads -----------------------------------------------------

    def nodes(self) -> list[Node]:
        rows = self._db().execute(
            "SELECT id, kind, lang, path, name, qualname, start_line, end_line FROM nodes"
        )
        return [self._node_from_row(row) for row in rows]

    def node(self, node_id: str) -> Node | None:
        """Return one node by id, or None when it is not stored."""
        row = (
            self._db()
            .execute(
                "SELECT id, kind, lang, path, name, qualname, start_line, end_line"
                " FROM nodes WHERE id = ?",
                (node_id,),
            )
            .fetchone()
        )
        if row is None:
            return None
        return self._node_from_row(row)

    @staticmethod
    def _node_from_row(row: sqlite3.Row) -> Node:
        return Node(
            id=row["id"],
            kind=cast(NodeKind, row["kind"]),
            lang=row["lang"],
            path=row["path"],
            name=row["name"],
            qualname=row["qualname"],
            start_line=row["start_line"],
            end_line=row["end_line"],
        )

    def edges(self) -> list[Edge]:
        rows = self._db().execute("SELECT src, dst, kind, confidence FROM edges")
        return [self._edge_from_row(row) for row in rows]

    def edges_of(self, node_id: str) -> list[Edge]:
        """Return every edge touching ``node_id`` in either direction."""
        rows = self._db().execute(
            "SELECT src, dst, kind, confidence FROM edges WHERE src = ? OR dst = ?",
            (node_id, node_id),
        )
        return [self._edge_from_row(row) for row in rows]

    @staticmethod
    def _edge_from_row(row: sqlite3.Row) -> Edge:
        return Edge(
            src=row["src"],
            dst=row["dst"],
            kind=cast(EdgeKind, row["kind"]),
            confidence=row["confidence"],
        )

    def node_hashes(self) -> dict[str, str]:
        """Return the stored body hash of every node."""
        rows = self._db().execute("SELECT id, sha256 FROM node_hashes")
        return {row["id"]: row["sha256"] for row in rows}

    def files(self) -> list[FileRecord]:
        rows = self._db().execute(
            "SELECT path, lang, sha256, size, line_count FROM files ORDER BY path"
        )
        return [
            FileRecord(
                path=row["path"],
                lang=row["lang"],
                sha256=row["sha256"],
                size=row["size"],
                line_count=row["line_count"],
            )
            for row in rows
        ]

    def refs(self) -> list[RefRecord]:
        rows = self._db().execute(
            "SELECT path, src_id, name, edge_kind, start_byte, receiver FROM refs"
        )
        return [
            RefRecord(
                path=row["path"],
                src_id=row["src_id"],
                name=row["name"],
                edge_kind=cast(EdgeKind, row["edge_kind"]),
                start_byte=row["start_byte"],
                receiver=row["receiver"],
            )
            for row in rows
        ]

    def imports(self) -> list[ImportRecord]:
        """Return persisted Python import bindings."""
        rows = self._db().execute("SELECT path, alias, form, module_spec, name FROM imports")
        return [
            ImportRecord(row["path"], row["alias"], row["form"], row["module_spec"], row["name"])
            for row in rows
        ]

    def set_import_resolutions(self, rows: Iterable[tuple[str, str | None, str, str]]) -> None:
        """Refresh binding kinds and module files as the indexed module set changes."""
        self._db().executemany(
            "UPDATE imports SET kind = ?, module_file = ? WHERE path = ? AND alias = ?",
            rows,
        )

    def count_files(self) -> int:
        row = self._db().execute("SELECT COUNT(*) FROM files").fetchone()
        return int(row[0])

    def count_nodes(self) -> int:
        row = self._db().execute("SELECT COUNT(*) FROM nodes").fetchone()
        return int(row[0])

    def count_edges(self) -> int:
        row = self._db().execute("SELECT COUNT(*) FROM edges").fetchone()
        return int(row[0])

    def language_counts(self) -> dict[str, int]:
        rows = self._db().execute(
            "SELECT lang, COUNT(*) AS n FROM files GROUP BY lang ORDER BY lang"
        )
        return {row["lang"]: int(row["n"]) for row in rows}

    # -- graph writes ----------------------------------------------------

    def replace_file(
        self,
        record: FileRecord,
        nodes: Sequence[Node],
        contains: Sequence[Edge],
        refs: Sequence[RefRecord],
        hashes: dict[str, str],
        imports: Sequence[ImportRecord] = (),
    ) -> None:
        """Replace the stored graph contribution of one file."""
        conn = self._db()
        self._delete_graph(record.path)
        conn.execute(
            "INSERT INTO files (path, lang, sha256, size, line_count) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(path) DO UPDATE SET lang = excluded.lang, sha256 = excluded.sha256,"
            " size = excluded.size, line_count = excluded.line_count",
            (record.path, record.lang, record.sha256, record.size, record.line_count),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO nodes"
            " (id, kind, lang, path, name, qualname, start_line, end_line)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    node.id,
                    node.kind,
                    node.lang,
                    node.path,
                    node.name,
                    node.qualname,
                    node.start_line,
                    node.end_line,
                )
                for node in nodes
            ],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO edges (src, dst, kind, confidence) VALUES (?, ?, ?, ?)",
            [(edge.src, edge.dst, edge.kind, edge.confidence) for edge in contains],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO node_hashes (id, sha256) VALUES (?, ?)",
            list(hashes.items()),
        )
        conn.executemany(
            "INSERT INTO refs (path, src_id, name, edge_kind, start_byte, receiver)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (ref.path, ref.src_id, ref.name, ref.edge_kind, ref.start_byte, ref.receiver)
                for ref in refs
            ],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO imports (path, alias, kind, form, module_spec, name)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    item.path,
                    item.alias,
                    "module" if item.form == "module" else "symbol",
                    item.form,
                    item.module_spec,
                    item.name,
                )
                for item in imports
            ],
        )
        conn.commit()

    def remove_file(self, path: str) -> None:
        """Remove a file and everything stored for it."""
        conn = self._db()
        self._delete_graph(path)
        conn.execute("DELETE FROM files WHERE path = ?", (path,))
        conn.commit()

    def clear_call_edges(self) -> None:
        self._db().execute("DELETE FROM edges WHERE kind IN ('calls', 'references')")

    def add_edges(self, edges: Iterable[Edge]) -> None:
        self._db().executemany(
            "INSERT OR IGNORE INTO edges (src, dst, kind, confidence) VALUES (?, ?, ?, ?)",
            [(edge.src, edge.dst, edge.kind, edge.confidence) for edge in edges],
        )

    def commit(self) -> None:
        self._db().commit()

    def _delete_graph(self, path: str) -> None:
        conn = self._db()
        conn.execute(
            "DELETE FROM edges WHERE src = ?"
            " OR src IN (SELECT id FROM nodes WHERE path = ?)"
            " OR dst IN (SELECT id FROM nodes WHERE path = ?)",
            (path, path, path),
        )
        conn.execute(
            "DELETE FROM node_hashes WHERE id IN (SELECT id FROM nodes WHERE path = ?)",
            (path,),
        )
        conn.execute("DELETE FROM nodes WHERE path = ?", (path,))
        conn.execute("DELETE FROM refs WHERE path = ?", (path,))
        conn.execute("DELETE FROM imports WHERE path = ?", (path,))

    # -- event log -------------------------------------------------------

    def events_since(self, after_seq: int) -> list[Event]:
        rows = self._db().execute(
            "SELECT seq, ts, type, payload FROM events WHERE seq > ? ORDER BY seq",
            (after_seq,),
        )
        return [
            Event(
                seq=row["seq"],
                ts=row["ts"],
                type=row["type"],
                payload=json.loads(row["payload"]),
            )
            for row in rows
        ]

    def latest_event(self, type: str) -> Event | None:
        """Return the newest event of ``type``, or None if it has never happened."""
        row = (
            self._db()
            .execute(
                "SELECT seq, ts, type, payload FROM events WHERE type = ?"
                " ORDER BY seq DESC LIMIT 1",
                (type,),
            )
            .fetchone()
        )
        if row is None:
            return None
        return Event(
            seq=row["seq"],
            ts=row["ts"],
            type=row["type"],
            payload=json.loads(row["payload"]),
        )

    def event(self, seq: int) -> Event | None:
        """Return the event at an exact sequence, if present."""
        row = (
            self._db()
            .execute("SELECT seq, ts, type, payload FROM events WHERE seq = ?", (seq,))
            .fetchone()
        )
        if row is None:
            return None
        return Event(
            seq=row["seq"], ts=row["ts"], type=row["type"], payload=json.loads(row["payload"])
        )

    def latest_seq(self) -> int:
        """Return the sequence number of the newest event (0 when the log is empty)."""
        row = self._db().execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
        return int(row[0])

    def append_event(
        self, type: str, payload: dict[str, Any], *, relink_file_versions_from: int | None = None
    ) -> Event:
        ts = datetime.now(UTC).isoformat()
        conn = self._db()
        cursor = conn.execute(
            "INSERT INTO events (ts, type, payload) VALUES (?, ?, ?)",
            (ts, type, json.dumps(payload)),
        )
        seq = cursor.lastrowid
        if seq is None:
            raise RuntimeError("SQLite did not assign an event sequence number")
        if relink_file_versions_from is not None:
            conn.execute(
                "UPDATE file_versions SET seq = ? WHERE seq = ?",
                (seq, relink_file_versions_from),
            )
        conn.commit()
        return Event(seq=seq, ts=ts, type=type, payload=payload)

    def file_versions(self) -> list[tuple[int, str, str | None]]:
        """Return snapshot references in event order."""
        rows = self._db().execute(
            "SELECT seq, path, blob_sha FROM file_versions ORDER BY seq, path"
        )
        return [(int(row[0]), str(row[1]), row[2]) for row in rows]

    def add_file_versions(self, seq: int, versions: Mapping[str, str | None]) -> None:
        """Attach snapshots to an existing event without changing the event log."""
        self._db().executemany(
            "INSERT INTO file_versions (seq, path, blob_sha) VALUES (?, ?, ?)",
            [(seq, path, sha) for path, sha in sorted(versions.items())],
        )
        self._db().commit()

    def last_check_seq(self) -> int:
        """Return the last successfully checked event sequence."""
        row = self._db().execute("SELECT value FROM meta WHERE key = 'last_check_seq'").fetchone()
        return int(row[0]) if row is not None else 0

    def advance_check_seq(self, seq: int) -> None:
        """Advance the cursor atomically, never discarding a newer check's cursor."""
        self._db().execute(
            "INSERT INTO meta (key, value) VALUES ('last_check_seq', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            " WHERE CAST(excluded.value AS INTEGER) > CAST(meta.value AS INTEGER)",
            (str(seq),),
        )
        self._db().commit()

    # -- test coverage and status ---------------------------------------

    def replace_coverage(self, coverage: Mapping[str, Iterable[str]]) -> None:
        """Replace the coverage rows of every test in ``coverage``."""
        conn = self._db()
        conn.executemany(
            "DELETE FROM test_coverage WHERE test_id = ?", [(test_id,) for test_id in coverage]
        )
        conn.executemany(
            "INSERT OR IGNORE INTO test_coverage (test_id, node_id) VALUES (?, ?)",
            [
                (test_id, node_id)
                for test_id, node_ids in coverage.items()
                for node_id in sorted(set(node_ids))
            ],
        )
        conn.commit()

    def coverage_by_node(self) -> dict[str, set[str]]:
        """Return covered node id -> ids of the tests that cover it."""
        rows = self._db().execute("SELECT test_id, node_id FROM test_coverage")
        coverage: dict[str, set[str]] = {}
        for row in rows:
            coverage.setdefault(row["node_id"], set()).add(row["test_id"])
        return coverage

    def coverage_counts(self) -> tuple[int, int]:
        """Return ``(tests with coverage rows, distinct covered nodes)``."""
        row = (
            self._db()
            .execute("SELECT COUNT(DISTINCT test_id), COUNT(DISTINCT node_id) FROM test_coverage")
            .fetchone()
        )
        return int(row[0]), int(row[1])

    def set_test_statuses(self, rows: Iterable[tuple[str, str, str, str, str | None]]) -> None:
        """Upsert statuses and history in transactions of at most 200 tests."""
        data = list(rows)
        for offset in range(0, len(data), 200):
            batch = data[offset : offset + 200]
            seq = self.latest_seq()
            self._db().executemany(
                "INSERT INTO test_status (test_id, status, run_id, finished_at, detail)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(test_id) DO UPDATE SET status = excluded.status,"
                " run_id = excluded.run_id, finished_at = excluded.finished_at,"
                " detail = excluded.detail",
                batch,
            )
            self._db().executemany(
                "INSERT INTO test_history (seq, test_id, status, run_id, detail)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (seq, test_id, status, run_id, detail)
                    for test_id, status, run_id, _, detail in batch
                ],
            )
            self._db().commit()

    def add_rerun_history(self, run_id: str, statuses: Mapping[str, str]) -> None:
        """Record the rerun without replacing the original current failure."""
        seq = self.latest_seq()
        self._db().executemany(
            "INSERT INTO test_history (seq, test_id, status, run_id, rerun) VALUES (?, ?, ?, ?, 1)",
            [(seq, test_id, status, run_id) for test_id, status in sorted(statuses.items())],
        )
        self._db().commit()

    def test_history(self) -> list[dict[str, Any]]:
        """Return per-test observations, including reruns, in observation order."""
        rows = self._db().execute(
            "SELECT seq, test_id, status, run_id, detail, rerun FROM test_history ORDER BY id"
        )
        return [dict(row) for row in rows]

    def test_statuses(self) -> dict[str, str]:
        """Return test id -> latest status."""
        rows = self._db().execute("SELECT test_id, status FROM test_status")
        return {row["test_id"]: row["status"] for row in rows}

    def test_run_ids(self) -> dict[str, str]:
        """Return the run associated with each currently stored test status."""
        rows = self._db().execute("SELECT test_id, run_id FROM test_status")
        return {row["test_id"]: row["run_id"] for row in rows}

    def test_statuses_for_run(self, run_id: str) -> dict[str, str]:
        """Return only test results produced by a particular run."""
        rows = self._db().execute(
            "SELECT test_id, status FROM test_status WHERE run_id = ?", (run_id,)
        )
        return {row["test_id"]: row["status"] for row in rows}

    def test_details(self) -> dict[str, str]:
        """Return test id -> stored ``test.result`` payload as JSON, for tests that have one."""
        rows = self._db().execute(
            "SELECT test_id, detail FROM test_status WHERE detail IS NOT NULL"
        )
        return {row["test_id"]: str(row["detail"]) for row in rows}

    def benchmark_snapshot(
        self,
    ) -> tuple[list[tuple[str, str, str, str, str | None]], list[tuple[str, str]]]:
        """Capture mutable test state for an isolated benchmark baseline."""
        statuses = self._db().execute(
            "SELECT test_id, status, run_id, finished_at, detail FROM test_status"
        )
        coverage = self._db().execute("SELECT test_id, node_id FROM test_coverage")
        return ([tuple(row) for row in statuses], [tuple(row) for row in coverage])

    def restore_benchmark_snapshot(
        self,
        statuses: list[tuple[str, str, str, str, str | None]],
        coverage: list[tuple[str, str]],
    ) -> None:
        """Restore test state in the benchmark's private store; events remain append-only."""
        conn = self._db()
        conn.execute("DELETE FROM test_status")
        conn.execute("DELETE FROM test_coverage")
        conn.executemany("INSERT INTO test_status VALUES (?, ?, ?, ?, ?)", statuses)
        conn.executemany("INSERT INTO test_coverage VALUES (?, ?)", coverage)
        conn.commit()
