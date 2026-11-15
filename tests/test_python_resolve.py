"""Python import and receiver resolution across incremental graph rebuilds."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store


def _write(root: Path, path: str, source: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8", newline="\n")


def _edges(state: Path) -> set[tuple[str, str, float]]:
    with Store(db_path(state)) as store:
        return {
            (edge.src, edge.dst, edge.confidence) for edge in store.edges() if edge.kind == "calls"
        }


def test_relative_module_alias_class_and_function_scope(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    _write(root, "pkg/__init__.py", "")
    _write(
        root,
        "pkg/util.py",
        "def f():\n    return 1\ndef module_call():\n    pass\ndef inside():\n    pass\n",
    )
    _write(root, "pkg/sub/__init__.py", "")
    _write(
        root,
        "pkg/sub/main.py",
        "from ..util import f as relative\n"
        "import pkg.util as m\n"
        "from ..util import *\n"
        "class Thing:\n"
        "    @classmethod\n"
        "    def run(cls):\n"
        "        cls.f()\n"
        "        relative()\n"
        "        m.module_call()\n"
        "        from ..util import inside as inner\n"
        "        inner()\n"
        "    def f(self):\n"
        "        pass\n",
    )
    summary = Indexer(root, state).index()
    edges = _edges(state)
    caller = "pkg/sub/main.py::Thing.run"
    assert (caller, "pkg/sub/main.py::Thing.f", 0.9) in edges
    assert (caller, "pkg/util.py::f", 0.95) in edges
    assert (caller, "pkg/util.py::module_call", 0.95) in edges
    assert (caller, "pkg/util.py::inside", 0.95) in edges
    assert summary.unresolved_refs == 0
    with Store(db_path(state)) as store:
        aliases = {item.alias for item in store.imports()}
    assert aliases == {"relative", "m", "inner"}


def test_ambiguous_absolute_module_is_unresolved(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    _write(root, "a/common.py", "def action():\n    pass\n")
    _write(root, "b/common.py", "def other():\n    pass\n")
    _write(root, "main.py", "import common as c\ndef run():\n    c.action()\n")
    summary = Indexer(root, state).index()
    assert summary.unresolved_refs == 1
    assert summary.external_refs == 0
    assert not _edges(state)


def test_bindings_follow_modules_added_or_removed_incrementally(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    _write(root, "main.py", "from pkg.util import f\ndef run():\n    f()\n")
    first = Indexer(root, state).index()
    assert first.external_refs == 1
    _write(root, "pkg/util.py", "def f():\n    pass\n")
    second = Indexer(root, state).index()
    assert second.reparsed_files == 1
    assert second.external_refs == 0
    assert ("main.py::run", "pkg/util.py::f", 0.95) in _edges(state)
    with closing(sqlite3.connect(db_path(state))) as db:
        assert db.execute("SELECT kind, module_file FROM imports WHERE alias = 'f'").fetchone() == (
            "symbol",
            "pkg/util.py",
        )
    (root / "pkg" / "util.py").unlink()
    third = Indexer(root, state).index()
    assert third.external_refs == 1
    assert not _edges(state)


def test_shortest_module_builtins_externals_and_receivers(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    _write(root, "mod.py", "def work():\n    pass\n")
    _write(root, "other/mod.py", "def work():\n    pass\n")
    _write(root, "unrelated.py", "def get():\n    pass\n")
    _write(
        root,
        "main.py",
        "import mod\nfrom missing import call as external\n"
        "def run(value):\n    mod.work()\n    external()\n    len(value)\n    value.get()\n",
    )
    summary = Indexer(root, state).index()
    assert (summary.unresolved_refs, summary.builtin_refs, summary.external_refs) == (1, 1, 1)
    assert _edges(state) == {("main.py::run", "mod.py::work", 0.95)}
    with Store(db_path(state)) as store:
        event = store.latest_event("graph.indexed")
    assert event is not None
    assert (event.payload["builtin_refs"], event.payload["external_refs"]) == (1, 1)


def test_relative_package_import_and_unaliased_dotted_import(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    _write(root, "pkg/__init__.py", "def public():\n    pass\n")
    _write(root, "pkg/util.py", "def helper():\n    pass\n")
    _write(
        root,
        "pkg/main.py",
        "from . import util\nimport pkg.util\ndef run():\n    util.helper()\n    pkg.public()\n",
    )
    summary = Indexer(root, state).index()
    assert summary.unresolved_refs == 0
    assert _edges(state) == {
        ("pkg/main.py::run", "pkg/util.py::helper", 0.95),
        ("pkg/main.py::run", "pkg/__init__.py::public", 0.95),
    }
