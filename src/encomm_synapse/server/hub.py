"""SYNAPSE hub: project registry, folder browser and one mounted map per project."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import threading
import time
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

import encomm_synapse
from encomm_synapse import jobs
from encomm_synapse.checks.service import CheckService
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.live.runtime import RuntimeService
from encomm_synapse.llm.client import LlmError, complete
from encomm_synapse.llm.config import load_config as load_llm_config
from encomm_synapse.llm.config import merge_masks, public_config
from encomm_synapse.llm.config import save_config as save_llm_config
from encomm_synapse.llm.discovery import local_models, models
from encomm_synapse.paths import db_path
from encomm_synapse.projects import Project, ProjectRegistry
from encomm_synapse.server.app import WEB_DIR, create_app
from encomm_synapse.server.hub_events import install_hub_events
from encomm_synapse.server.responsiveness import LoopWatchdog, install_busy_handling
from encomm_synapse.server.security import UNSAFE_METHODS, origin_refused
from encomm_synapse.server.tests import TestService
from encomm_synapse.store import Store

DEFAULT_HOSTS = ["127.0.0.1", "localhost"]
CHANGED_WINDOW = timedelta(hours=1)
CHANGED_LOOKBACK = 5000


class AddProjectBody(BaseModel):
    """Body of ``POST /api/projects``."""

    path: str


@dataclass
class _Runtime:
    """Mutable per-project state owned by the hub."""

    project: Project
    state_dir: Path
    status: str = "idle"
    error: str | None = None
    live: LiveIndexer | None = None
    stopped: bool = False


def _changed_last_hour(store: Store, now: datetime | None = None) -> int:
    """Count distinct nodes named by ``node.changed`` events in the last hour."""
    cutoff = (now or datetime.now(UTC)) - CHANGED_WINDOW
    start = max(0, store.latest_seq() - CHANGED_LOOKBACK)
    changed: set[str] = set()
    for event in store.events_since(start):
        if event.type != "node.changed":
            continue
        try:
            stamp = datetime.fromisoformat(event.ts)
        except ValueError:
            continue
        if stamp < cutoff:
            continue
        for change in event.payload.get("changes", []):
            node_id = change.get("id")
            if isinstance(node_id, str):
                changed.add(node_id)
    return len(changed)


def _is_directory(path: Path) -> bool:
    """Return True only for directories; permission errors count as not a directory."""
    try:
        return stat.S_ISDIR(path.stat().st_mode)
    except OSError:
        return False


def create_hub_app(
    config_dir: Path,
    *,
    watch: bool = True,
    allowed_hosts: list[str] | None = None,
    instance_token: str | None = None,
    request_shutdown: Callable[[], None] | None = None,
) -> FastAPI:
    """Build the projects hub; ``config_dir`` holds ``projects.json`` and the states."""
    hosts = list(allowed_hosts) if allowed_hosts is not None else list(DEFAULT_HOSTS)
    jobs.reopen(config_dir)
    registry = ProjectRegistry(config_dir)
    runtimes: dict[str, _Runtime] = {}
    services: dict[str, TestService] = {}
    check_services: dict[str, CheckService] = {}
    runtime_services: dict[str, RuntimeService] = {}
    mounted: set[str] = set()
    threads: list[threading.Thread] = []
    lock = threading.Lock()
    watchdog = LoopWatchdog(config_dir)

    def _mount(project: Project) -> None:
        if project.id in mounted:
            return
        project_app = create_app(
            Path(project.path), config_dir / project.id, allowed_hosts=hosts, config_dir=config_dir
        )
        app.mount(f"/p/{project.id}", project_app)
        services[project.id] = project_app.state.test_service
        check_services[project.id] = project_app.state.check_service
        runtime_services[project.id] = project_app.state.runtime_service
        mounted.add(project.id)

    def _runtime_for(project: Project) -> _Runtime:
        runtime = runtimes.get(project.id)
        if runtime is None:
            runtime = _Runtime(project, config_dir / project.id)
            runtimes[project.id] = runtime
        return runtime

    def _start_watcher(runtime: _Runtime) -> None:
        with lock:
            if runtime.stopped or runtime.live is not None or not watch:
                return
            if not _is_directory(Path(runtime.project.path)):
                return
            live = LiveIndexer(Path(runtime.project.path), runtime.state_dir)
            service = services.get(runtime.project.id)
            if service is not None:
                live.on_changes = lambda changes, service=service: service.notify_change(
                    [change.id for change in changes if change.change in ("added", "modified")]
                )
            check_service = check_services.get(runtime.project.id)
            if check_service is not None:
                live.on_pass = check_service.schedule
            runtime.live = live
            live.start()

    def _index(project_id: str) -> None:
        with lock:
            runtime = runtimes.get(project_id)
            if runtime is None:
                return
            runtime.status = "indexing"
            runtime.error = None
        try:
            Indexer(Path(runtime.project.path), runtime.state_dir).index()
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            with lock:
                if not runtime.stopped:
                    runtime.status = "error"
                    runtime.error = str(exc)
            return
        with lock:
            if runtime.stopped:
                return
            runtime.status = "ready"
        _start_watcher(runtime)
        check_service = check_services.get(project_id)
        if check_service is not None:
            check_service.schedule(0.0)
        runtime_service = runtime_services.get(project_id)
        if runtime_service is not None:
            runtime_service.start()

    def _launch(project: Project) -> None:
        thread = threading.Thread(
            target=_index,
            args=(project.id,),
            name=f"synapse-index-{project.id[:8]}",
            daemon=True,
        )
        with lock:
            threads.append(thread)
        thread.start()

    def _startup() -> None:
        for project in registry.list():
            runtime = _runtime_for(project)
            runtime.stopped = False
            if not _is_directory(Path(project.path)):
                continue
            _mount(project)
            _launch(project)

    def _shutdown() -> None:
        jobs.cancel(config_dir)
        with lock:
            pending = list(runtimes.values())
            running = list(threads)
            threads.clear()
        for service in services.values():
            service.stop()
        for runtime in pending:
            runtime.stopped = True
            live, runtime.live = runtime.live, None
            if live is not None:
                live.stop()
        for check_service in check_services.values():
            check_service.stop()
        for runtime_service in runtime_services.values():
            runtime_service.stop()
        for thread in running:
            thread.join(timeout=5)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await watchdog.start()
        await asyncio.to_thread(_startup)
        try:
            yield
        finally:
            await asyncio.to_thread(_shutdown)
            await watchdog.stop()

    app = FastAPI(
        title="SYNAPSE projects",
        version=encomm_synapse.__version__,
        lifespan=lifespan,
    )
    install_busy_handling(app)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.middleware("http")
    async def reject_foreign_origin(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if (
            request.method in UNSAFE_METHODS
            or request.url.path.startswith(
                ("/api/llm/local", "/api/llm/models/", "/api/hub/notifications")
            )
            or (
                request.url.path.startswith("/api/projects/")
                and request.url.path.endswith("/setup")
            )
        ):
            origin = request.headers.get("origin")
            host = request.headers.get("host")
            if request.headers.get("sec-fetch-site") == "cross-site" or origin_refused(
                origin, host, hosts
            ):
                return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        return await call_next(request)

    install_hub_events(app, config_dir, registry, hosts)

    @app.get("/api/instance")
    def instance(request: Request) -> dict[str, object]:
        import secrets

        if (
            instance_token is None
            or not secrets.compare_digest(
                request.headers.get("x-synapse-token", ""), instance_token
            )
            or origin_refused(request.headers.get("origin"), request.headers.get("host"), hosts)
        ):
            raise HTTPException(status_code=403, detail="forbidden")
        return {"app": "synapse", "version": encomm_synapse.__version__, "pid": os.getpid()}

    @app.post("/api/shutdown")
    async def shutdown(request: Request) -> dict[str, bool]:
        import secrets

        token_ok = instance_token is not None and secrets.compare_digest(
            request.headers.get("x-synapse-token", ""), instance_token
        )
        origin = request.headers.get("origin")
        if request_shutdown is None or not (
            token_ok or (origin and not origin_refused(origin, request.headers.get("host"), hosts))
        ):
            raise HTTPException(status_code=403, detail="forbidden")
        await asyncio.to_thread(jobs.cancel, config_dir)
        request_shutdown()
        return {"stopping": True}

    @app.get("/")
    def hub_page() -> FileResponse:
        return FileResponse(WEB_DIR / "hub.html")

    @app.get("/api/llm")
    def get_llm() -> dict[str, object]:
        try:
            return public_config(load_llm_config(config_dir))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid LLM configuration") from exc

    @app.put("/api/llm")
    def put_llm(body: dict[str, Any]) -> dict[str, object]:
        try:
            resolved = config_dir.resolve()
            if any(
                resolved == Path(project.path).resolve()
                or resolved.is_relative_to(Path(project.path).resolve())
                for project in registry.list()
            ):
                raise ValueError("LLM configuration directory must be outside every project")
            updated = merge_masks(body, load_llm_config(config_dir))
            save_llm_config(updated, config_dir)
            return public_config(updated)
        except ValidationError as exc:
            allowed = {
                "providers",
                "roles",
                "a",
                "b",
                "arbiter",
                "kind",
                "base_url",
                "model",
                "api_key",
                "api_key_env",
                "headers",
                "max_tokens",
                "max_rounds",
                "timeout_s",
                "max_context_chars",
                "auto_diagnose",
            }
            fields = [
                ".".join(str(part) if str(part) in allowed else "*" for part in item["loc"])
                or "roles"
                for item in exc.errors()
            ]
            raise HTTPException(
                status_code=400, detail="invalid fields: " + ", ".join(fields)
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="invalid LLM configuration or configuration directory"
            ) from exc

    @app.get("/api/llm/local")
    def find_local_models() -> list[dict[str, object]]:
        return local_models()

    @app.get("/api/llm/models/{provider_name}")
    def provider_models(provider_name: str) -> dict[str, object]:
        try:
            provider = load_llm_config(config_dir).providers.get(provider_name)
            if provider is None:
                raise HTTPException(status_code=404, detail="unknown provider")
            return {"models": models(provider)}
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=502, detail="model discovery failed") from exc

    def draft_provider(body: dict[str, Any]) -> Any:
        """Validate a user-entered endpoint, preserving saved masked credentials."""
        name = body.get("saved_name")
        name = name if isinstance(name, str) and name else "draft"
        raw = body.get("provider")
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail="invalid provider")
        try:
            candidate = merge_masks({"providers": {name: raw}}, load_llm_config(config_dir))
            return candidate.providers[name]
        except (ValidationError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="invalid provider") from exc

    @app.post("/api/llm/models")
    def draft_models(body: dict[str, Any]) -> dict[str, object]:
        provider = draft_provider(body)
        try:
            return {"models": models(provider, timeout=10)}
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=502, detail="Could not list models; enter a model name."
            ) from exc

    @app.post("/api/llm/test")
    def test_draft(body: dict[str, Any]) -> dict[str, Any]:
        provider = draft_provider(body)
        try:
            started = time.monotonic()
            complete(provider, "Reply briefly.", "Say OK.", 20)
            return {"ok": True, "latency_ms": int((time.monotonic() - started) * 1000)}
        except LlmError as exc:
            return {"ok": False, "error": str(exc)}

    @app.post("/api/llm/test/{provider_name}")
    def test_llm(provider_name: str) -> dict[str, Any]:
        try:
            config = load_llm_config(config_dir)
            provider = config.providers.get(provider_name)
            if provider is None:
                raise HTTPException(status_code=404, detail="unknown provider")
            started = time.monotonic()
            complete(provider, "Reply briefly.", "Say OK.", config.timeout_s)
            return {"ok": True, "latency_ms": int((time.monotonic() - started) * 1000)}
        except LlmError as exc:
            return {"ok": False, "error": str(exc)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid LLM configuration") from exc

    @app.get("/api/projects")
    def list_projects() -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for project in registry.list():
            runtime = runtimes.get(project.id)
            state_dir = config_dir / project.id
            files = 0
            symbols = 0
            indexed_at: str | None = None
            changed = 0
            if db_path(state_dir).is_file():
                with Store(db_path(state_dir)) as store:
                    files = store.count_files()
                    symbols = max(0, store.count_nodes() - files)
                    latest = store.latest_event("graph.indexed")
                    indexed_at = latest.ts if latest is not None else None
                    changed = _changed_last_hour(store)
            entries.append(
                {
                    "id": project.id,
                    "name": project.name,
                    "path": project.path,
                    "exists": _is_directory(Path(project.path)),
                    "files": files,
                    "symbols": symbols,
                    "status": runtime.status if runtime is not None else "idle",
                    "error": runtime.error if runtime is not None else None,
                    "indexed_at": indexed_at,
                    "changed_last_hour": changed,
                    "watching": runtime is not None and runtime.live is not None,
                }
            )
        return entries

    @app.post("/api/projects")
    def add_project(body: AddProjectBody) -> JSONResponse:
        try:
            project = registry.add(Path(body.path))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        _mount(project)
        with lock:
            runtime = _runtime_for(project)
            ready = runtime.status == "ready"
            indexing = runtime.status == "indexing"
        if ready:
            return JSONResponse({"id": project.id, "status": "ready"}, status_code=200)
        if not indexing:
            _launch(project)
        return JSONResponse({"id": project.id, "status": "indexing"}, status_code=202)

    @app.get("/api/projects/{project_id}/setup")
    def project_setup(project_id: str) -> dict[str, Any]:
        from encomm_synapse.doctor import _mcp_registration

        project = registry.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="unknown project")
        return {
            "mcp": _mcp_registration(Path(project.path)),
            "instructions": (
                "Before you finish a task, call `synapse_check`. If it reports `broken`, "
                "fix the regressions it lists (or explain why the test is wrong) and call it again."
            ),
        }

    @app.get("/api/projects/{project_id}/status")
    def project_status(project_id: str) -> dict[str, Any]:
        if registry.get(project_id) is None:
            raise HTTPException(status_code=404, detail=f"unknown project: {project_id}")
        runtime = runtimes.get(project_id)
        return {
            "status": runtime.status if runtime is not None else "idle",
            "error": runtime.error if runtime is not None else None,
        }

    @app.delete("/api/projects/{project_id}")
    def remove_project(project_id: str) -> dict[str, Any]:
        if not registry.remove(project_id):
            raise HTTPException(status_code=404, detail=f"unknown project: {project_id}")
        with lock:
            runtime = runtimes.pop(project_id, None)
            if runtime is not None:
                runtime.stopped = True
        if runtime is not None:
            live, runtime.live = runtime.live, None
            if live is not None:
                live.stop()
        service = services.pop(project_id, None)
        if service is not None:
            service.stop()
        check_service = check_services.pop(project_id, None)
        if check_service is not None:
            check_service.stop()
        runtime_service = runtime_services.pop(project_id, None)
        if runtime_service is not None:
            runtime_service.stop()
        return {"id": project_id, "removed": True}

    @app.get("/api/fs/roots")
    def fs_roots() -> list[dict[str, str]]:
        roots: list[dict[str, str]] = []
        seen: set[str] = set()

        def push(path: Path, label: str) -> None:
            resolved = path.expanduser().resolve()
            if not _is_directory(resolved):
                return
            key = os.path.normcase(str(resolved))
            if key in seen:
                return
            seen.add(key)
            roots.append({"path": str(resolved), "label": label})

        if sys.platform == "win32":
            for drive in os.listdrives():
                push(Path(drive), drive.rstrip("\\/") or drive)
        else:
            push(Path("/"), "/")
        home = Path.home()
        push(home, "Home")
        push(home / "Desktop", "Desktop")
        return roots

    @app.get("/api/fs/list")
    def fs_list(path: str) -> dict[str, Any]:
        directory = Path(path).expanduser()
        try:
            info = directory.stat()
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=f"permission denied: {path}") from exc
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"not a directory: {path}") from exc
        if not stat.S_ISDIR(info.st_mode):
            raise HTTPException(status_code=400, detail=f"not a directory: {path}")
        try:
            entries = sorted(directory.iterdir(), key=lambda item: item.name.casefold())
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=f"permission denied: {path}") from exc
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"cannot list {path}: {exc}") from exc

        dirs: list[dict[str, Any]] = []
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            dirs.append(
                {
                    "name": entry.name,
                    "path": str(entry),
                    "is_git": (entry / ".git").exists(),
                }
            )
        resolved = directory.resolve()
        parent = resolved.parent
        return {
            "path": str(resolved),
            "parent": str(parent) if parent != resolved else None,
            "dirs": dirs,
        }

    return app
