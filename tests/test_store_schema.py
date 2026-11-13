"""Schema versioning: an outdated cache database is rebuilt when opened."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from encomm_synapse.paths import db_path
from encomm_synapse.store import SCHEMA_VERSION, Store

TABLES = {"meta", "files", "nodes", "node_hashes", "edges", "events"}


def _table_names(store_file: Path) -> set[str]:
    with sqlite3.connect(store_file) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row[0] for row in rows}


def _schema_version(store_file: Path) -> str:
    with sqlite3.connect(store_file) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return str(row[0])


def test_different_schema_version_rebuilds_the_database(tmp_path: Path) -> None:
    store_file = db_path(tmp_path / "state")
    store_file.parent.mkdir(parents=True)
    with sqlite3.connect(store_file) as conn:
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta (key, value) VALUES ('schema_version', '1');
            CREATE TABLE files (path TEXT PRIMARY KEY);
            INSERT INTO files (path) VALUES ('stale.py');
            CREATE TABLE nodes (id TEXT PRIMARY KEY);
            INSERT INTO nodes (id) VALUES ('stale.py');
            """
        )

    with Store(store_file) as store:
        assert store.count_files() == 0
        assert store.nodes() == []
        assert store.node_hashes() == {}

    assert _schema_version(store_file) == SCHEMA_VERSION
    assert _table_names(store_file) >= TABLES


def test_missing_schema_version_rebuilds_the_database(tmp_path: Path) -> None:
    store_file = db_path(tmp_path / "state")
    store_file.parent.mkdir(parents=True)
    with sqlite3.connect(store_file) as conn:
        conn.executescript(
            """
            CREATE TABLE nodes (id TEXT PRIMARY KEY);
            INSERT INTO nodes (id) VALUES ('stale.py');
            """
        )

    with Store(store_file) as store:
        assert store.nodes() == []

    assert _schema_version(store_file) == SCHEMA_VERSION
    assert _table_names(store_file) >= TABLES
