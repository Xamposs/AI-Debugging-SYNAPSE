"""HTTP API and static UI for one indexed target repository."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import encomm_synapse
from encomm_synapse.model import Edge, Node
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
SNIPPET_LINES = 60
SIGNAL_KINDS = frozenset({"calls", "references"})


def _read_snippet(root: Path, node: Node) -> str:
    """Return the first up-to-60 source lines of ``node``'s file, decoded as UTF-8."""
    try:
        data = (root / node.path).read_bytes()
    except OSError:
        return ""
    lines = data.decode("utf-8", "replace").splitlines()
    start = max(1, node.start_line)
    end = min(node.end_line, start + SNIPPET_LINES - 1)
    return "\n".join(lines[start - 1 : end])


def _edge_object(edge: Edge) -> dict[str, Any]:
    return {
        "src": edge.src,
        "dst": edge.dst,
        "kind": edge.kind,
        "confidence": edge.confidence,
    }


def create_app(root: Path, state_dir: Path) -> FastAPI:
    """Build the application for ``root``, reading state from ``state_dir``."""
    app = FastAPI(title="SYNAPSE", version=encomm_synapse.__version__)
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.get("/")
    def index_page() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": encomm_synapse.__version__}

    @app.get("/api/graph")
    def graph() -> dict[str, Any]:
        with Store(db_path(state_dir)) as store:
            nodes = store.nodes()
            edges = store.edges()
            latest = store.latest_event("graph.indexed")

        degree: dict[str, int] = {}
        for edge in edges:
            if edge.kind in SIGNAL_KINDS:
                degree[edge.src] = degree.get(edge.src, 0) + 1
                degree[edge.dst] = degree.get(edge.dst, 0) + 1

        return {
            "root": root.name,
            "nodes": [{**node.model_dump(), "degree": degree.get(node.id, 0)} for node in nodes],
            "links": [
                {
                    "source": edge.src,
                    "target": edge.dst,
                    "kind": edge.kind,
                    "confidence": edge.confidence,
                }
                for edge in edges
            ],
            "summary": latest.payload if latest is not None else None,
        }

    @app.get("/api/node/{node_id:path}")
    def node_detail(node_id: str) -> dict[str, Any]:
        with Store(db_path(state_dir)) as store:
            nodes = store.nodes()
            edges = store.edges()

        node = next((candidate for candidate in nodes if candidate.id == node_id), None)
        if node is None:
            raise HTTPException(status_code=404, detail=f"unknown node: {node_id}")

        incoming = [edge for edge in edges if edge.dst == node_id]
        outgoing = [edge for edge in edges if edge.src == node_id]
        return {
            "node": node.model_dump(),
            "incoming": [_edge_object(edge) for edge in incoming],
            "outgoing": [_edge_object(edge) for edge in outgoing],
            "snippet": _read_snippet(root, node),
        }

    return app
