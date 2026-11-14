"""Tests for the aggregated map views and the in-memory view cache."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.model import Event
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store
from encomm_synapse.view.aggregate import build_view, clear_cache

FIXTURES = Path(__file__).parent / "fixtures"


def _state(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "py_small", root)
    state = tmp_path / "state"
    Indexer(root, state).index()
    return state


def _nodes(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {node["id"]: node for node in view["nodes"]}


def test_files_scope_keeps_only_the_package(tmp_path: Path) -> None:
    view = build_view(_state(tmp_path), "files", "pkg")

    assert view["scope"] == "pkg"
    assert view["depth"] is None
    assert set(_nodes(view)) == {"pkg/__init__.py", "pkg/service.py", "pkg/store.py"}
    nodes = _nodes(view)
    assert nodes["pkg/service.py"]["external_in"] == 1
    assert nodes["pkg/service.py"]["external_out"] == 0
    assert [(link["source"], link["target"], link["weight"]) for link in view["links"]] == [
        ("pkg/service.py", "pkg/store.py", 3)
    ]


def test_packages_scope_uses_depths_below_the_scope(tmp_path: Path) -> None:
    view = build_view(_state(tmp_path), "packages", "pkg")

    assert view["depth"] == 2
    assert [(node["id"], node["files"], node["symbols"]) for node in view["nodes"]] == [
        ("pkg", 3, 7)
    ]
    assert view["links"] == []


def test_changed_at_is_set_only_for_changed_members(tmp_path: Path) -> None:
    state = _state(tmp_path)
    clear_cache()
    assert all(node["changed_at"] is None for node in build_view(state, "symbols", "pkg")["nodes"])

    with Store(db_path(state)) as store:
        event: Event = store.append_event(
            "node.changed",
            {
                "changes": [
                    {
                        "id": "pkg/service.py::run",
                        "change": "modified",
                        "kind": "function",
                        "path": "pkg/service.py",
                    }
                ],
                "changed_files": ["pkg/service.py"],
            },
        )
    clear_cache()
    nodes = _nodes(build_view(state, "symbols", "pkg"))

    assert nodes["pkg/service.py::run"]["changed_at"] == event.ts
    assert nodes["pkg/service.py::total"]["changed_at"] is None
    assert nodes["pkg/store.py::Store"]["changed_at"] is None


def test_cache_returns_the_same_view_until_the_graph_is_indexed_again(tmp_path: Path) -> None:
    state = _state(tmp_path)
    clear_cache()

    first = build_view(state, "packages", "")
    assert build_view(state, "packages", "") is first
    assert build_view(state, "files", "") is not first
    assert build_view(state, "packages", "pkg") is not first

    with Store(db_path(state)) as store:
        store.append_event("graph.indexed", {"nodes": 12})

    rebuilt = build_view(state, "packages", "")
    assert rebuilt is not first
    assert [(node["id"], node["layer"]) for node in rebuilt["nodes"]] == [
        (node["id"], node["layer"]) for node in first["nodes"]
    ]
