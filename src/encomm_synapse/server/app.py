"""HTTP API, WebSocket stream and static UI for one indexed target repository."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

import encomm_synapse
from encomm_synapse.analysis import suspects
from encomm_synapse.live import LiveIndexer
from encomm_synapse.model import Edge, Node, NodeChange
from encomm_synapse.paths import db_path
from encomm_synapse.server.diagnosis import DiagnosisService, install_diagnosis_api
from encomm_synapse.server.explorer import install_explorer
from encomm_synapse.server.isolation import IsolationService, install_isolation_api
from encomm_synapse.server.responsiveness import install_busy_handling
from encomm_synapse.server.security import guard_websocket, install_http_guard
from encomm_synapse.server.tests import TestService, install_test_api
from encomm_synapse.store import Store
from encomm_synapse.view.aggregate import ViewLevel, build_view

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
SNIPPET_LINES = 60
SIGNAL_KINDS = frozenset({"calls", "references", "http"})
MAX_EVENTS = 500
WS_POLL_S = 0.25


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


def create_app(
    root: Path,
    state_dir: Path,
    live: LiveIndexer | None = None,
    allowed_hosts: list[str] | None = None,
    config_dir: Path | None = None,
) -> FastAPI:
    """Build the application for ``root``, reading state from ``state_dir``.

    ``allowed_hosts`` enables the trusted-host check, the strict same-origin check for
    unsafe methods and the WebSocket origin check. ``None`` keeps the library default.
    """

    hosts = list(allowed_hosts) if allowed_hosts is not None else None
    from encomm_synapse.checks.service import CheckService
    from encomm_synapse.live.runtime import RuntimeService

    service = TestService(root, state_dir)
    check_service = CheckService(root, state_dir, config_dir)
    runtime_service = RuntimeService(root, state_dir, config_dir)
    diagnosis_service = DiagnosisService(root, state_dir, config_dir)
    isolation_service = IsolationService(root, state_dir, config_dir)

    def after_tests() -> None:
        isolation_service.auto_after_tests()
        diagnosis_service.auto_after_tests()

    service.on_finished = after_tests

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        def start() -> None:
            if live is not None:
                live.start()
            check_service.schedule(0.0)
            runtime_service.start()

        def stop() -> None:
            service.stop()
            check_service.stop()
            runtime_service.stop()
            if live is not None:
                live.stop()

        await asyncio.to_thread(start)
        try:
            yield
        finally:
            await asyncio.to_thread(stop)

    app = FastAPI(title="SYNAPSE", version=encomm_synapse.__version__, lifespan=lifespan)
    install_busy_handling(app)
    app.state.test_service = service
    app.state.check_service = check_service
    app.state.runtime_service = runtime_service
    app.state.diagnosis_service = diagnosis_service
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    if hosts is not None:
        install_http_guard(app, hosts)

    if live is not None:
        previous = live.on_changes
        previous_pass = live.on_pass

        def notify_checks() -> None:
            if previous_pass is not None:
                previous_pass()
            check_service.schedule()

        live.on_pass = notify_checks

        def notify_tests(changes: list[NodeChange]) -> None:
            if previous is not None:
                previous(changes)
            service.notify_change(
                [change.id for change in changes if change.change in ("added", "modified")]
            )

        live.on_changes = notify_tests

    install_test_api(app, service)
    install_diagnosis_api(app, diagnosis_service)
    install_isolation_api(app, isolation_service)
    install_explorer(app, root, state_dir)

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

    @app.get("/api/http")
    def http_links() -> dict[str, Any]:
        from encomm_synapse.graph.http_links import unmatched

        with Store(db_path(state_dir)) as store:
            return {
                "edges": [_edge_object(edge) for edge in store.edges() if edge.kind == "http"],
                "unmatched": unmatched(store),
            }

    @app.get("/api/events")
    def events(after: int = 0) -> list[dict[str, Any]]:
        with Store(db_path(state_dir)) as store:
            pending = store.events_since(after)
        return [event.model_dump() for event in pending[:MAX_EVENTS]]

    @app.get("/api/feed")
    def live_feed(after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        from encomm_synapse.feed import recent

        with Store(db_path(state_dir)) as store:
            return recent(store, after, max(1, min(limit, 500)))

    @app.get("/api/changes/{seq}/diff", response_class=PlainTextResponse)
    def diff(seq: int, node_id: str | None = None) -> PlainTextResponse:
        from encomm_synapse.live.snapshots import change_diff

        try:
            return PlainTextResponse(change_diff(state_dir, seq, node_id), media_type="text/x-diff")
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/view")
    def view(level: ViewLevel = "packages", scope: str = "") -> dict[str, Any]:
        return build_view(state_dir, level, scope)

    @app.get("/api/suspects")
    def suspect_list(limit: int = 20) -> list[dict[str, Any]]:
        return [
            {
                "node_id": suspect.node_id,
                "score": suspect.score,
                "proximity": suspect.proximity,
                "failed": suspect.failed,
                "passed": suspect.passed,
            }
            for suspect in suspects(state_dir, limit=max(1, limit))
        ]

    @app.get("/api/problems")
    def problem_list() -> list[dict[str, Any]]:
        from encomm_synapse.problems import problems

        return problems(state_dir, root)

    @app.get("/api/untested")
    def untested() -> list[dict[str, str]]:
        from encomm_synapse.analysis import untested_changes

        return untested_changes(state_dir)

    @app.get("/api/diagnostics")
    def diagnostic_list(path: str | None = None) -> list[dict[str, Any]]:
        from encomm_synapse.checks.runner import current

        return current(state_dir, path)

    @app.post("/api/checks/reset-baseline")
    def reset_checks_baseline() -> dict[str, Any]:
        from encomm_synapse.checks.runner import reset_baseline

        return {"checkers": reset_baseline(state_dir)}

    @app.get("/api/runtime")
    def runtime_errors() -> list[dict[str, Any]]:
        from encomm_synapse.live.runtime import errors

        return errors(state_dir)

    @app.get("/api/runtime/config")
    def runtime_config() -> dict[str, Any]:
        from encomm_synapse.live.runtime import load_config

        return load_config(state_dir)

    @app.put("/api/runtime/config")
    def update_runtime_config(body: dict[str, Any]) -> dict[str, Any]:
        from encomm_synapse.live.runtime import save_config

        try:
            return save_config(root, state_dir, body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/runtime/start")
    def start_runtime() -> dict[str, str]:
        try:
            runtime_service.launch_background()
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "started"}

    @app.get("/api/runs")
    def runs(limit: int = 50) -> list[dict[str, Any]]:
        from encomm_synapse.runs import run_history

        return run_history(state_dir, limit)

    @app.get("/api/node/{node_id:path}")
    def node_detail(node_id: str) -> dict[str, Any]:
        with Store(db_path(state_dir)) as store:
            node = store.node(node_id)
            if node is None:
                raise HTTPException(status_code=404, detail=f"unknown node: {node_id}")
            edges = store.edges_of(node_id)

        incoming = [edge for edge in edges if edge.dst == node_id]
        outgoing = [edge for edge in edges if edge.src == node_id]
        return {
            "node": node.model_dump(),
            "incoming": [_edge_object(edge) for edge in incoming],
            "outgoing": [_edge_object(edge) for edge in outgoing],
            "snippet": _read_snippet(root, node),
        }

    @app.websocket("/ws")
    async def stream(websocket: WebSocket, after: int | None = None) -> None:
        if hosts is not None and not await guard_websocket(websocket, hosts):
            return
        await websocket.accept()

        def read_events(cursor: int | None) -> tuple[int, list[Any]]:
            with Store(db_path(state_dir), timeout=1.0) as store:
                current = store.latest_seq() if cursor is None else cursor
                return current, store.events_since(current)

        seq = after

        disconnected = asyncio.Event()

        async def pump() -> None:
            try:
                while True:
                    await websocket.receive_text()
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                disconnected.set()

        pump_task = asyncio.create_task(pump())
        try:
            while not disconnected.is_set():
                try:
                    seq, pending = await asyncio.to_thread(read_events, seq)
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                        raise
                    await websocket.send_json({"type": "store.busy", "message": "busy, retrying"})
                    with suppress(TimeoutError):
                        await asyncio.wait_for(disconnected.wait(), timeout=WS_POLL_S)
                    continue
                for event in pending:
                    try:
                        await websocket.send_text(event.model_dump_json())
                    except (WebSocketDisconnect, RuntimeError):
                        return
                    seq = event.seq
                with suppress(TimeoutError):
                    await asyncio.wait_for(disconnected.wait(), timeout=WS_POLL_S)
        finally:
            pump_task.cancel()
            with suppress(asyncio.CancelledError):
                await pump_task

    return app
