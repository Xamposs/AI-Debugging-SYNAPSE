"""SYNAPSE hub: project registry, folder browser and one mounted map per project."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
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
from encomm_synapse.llm.accounts import is_account_preset, sync_account, sync_all
from encomm_synapse.llm.client import LlmError, complete
from encomm_synapse.llm.config import load_config as load_llm_config
from encomm_synapse.llm.config import merge_masks, public_config, redact, secrets
from encomm_synapse.llm.config import save_config as save_llm_config
from encomm_synapse.llm.discovery import local_models, models
from encomm_synapse.paths import db_path, default_config_dir
from encomm_synapse.project_safety import inspect_folder, looks_like_project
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
    confirmed: bool = False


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
            error_file = runtime.state_dir / "index-error.txt"
            try:
                if error_file.is_file():
                    runtime.error = error_file.read_text(encoding="utf-8")
                    runtime.status = "error"
            except OSError:
                pass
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
        root = Path(runtime.project.path).resolve()
        if runtime.state_dir.resolve().is_relative_to(root) or root.is_relative_to(
            config_dir.resolve()
        ):
            with lock:
                runtime.status = "error"
                runtime.error = (
                    "SYNAPSE state is inside this project; choose a separate state directory."
                )
            return
        try:
            Indexer(Path(runtime.project.path), runtime.state_dir).index()
        except Exception as exc:
            try:
                hidden = secrets(load_llm_config(config_dir))
                message = redact(
                    str(exc).splitlines()[0] if str(exc) else type(exc).__name__, hidden
                )
            except (OSError, ValueError):
                message = f"Indexing failed: {type(exc).__name__}"
            message = message[:250]
            try:
                runtime.state_dir.mkdir(parents=True, exist_ok=True)
                (runtime.state_dir / "index-error.txt").write_text(
                    message, encoding="utf-8", newline="\n"
                )
            except OSError:
                pass
            with lock:
                if not runtime.stopped:
                    runtime.status = "error"
                    runtime.error = message
            return
        with suppress(OSError):
            (runtime.state_dir / "index-error.txt").unlink(missing_ok=True)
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
        if config_dir.resolve() == default_config_dir().resolve():
            account_sync = threading.Thread(
                target=sync_all,
                args=(config_dir,),
                name="synapse-account-sync",
                daemon=True,
            )
            with lock:
                threads.append(account_sync)
            account_sync.start()
        for project in registry.list():
            runtime = _runtime_for(project)
            runtime.stopped = False
            if not _is_directory(Path(project.path)):
                continue
            root = Path(project.path).resolve()
            state = runtime.state_dir.resolve()
            if state.is_relative_to(root) or root.is_relative_to(config_dir.resolve()):
                runtime.status = "error"
                runtime.error = (
                    "SYNAPSE state is inside this project; choose a separate state directory."
                )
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
                (
                    "/api/llm/local",
                    "/api/llm/models/",
                    "/api/llm/cli/",
                    "/api/hub/notifications",
                    "/api/fs/check",
                )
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
                "cli",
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

    @app.get("/api/llm/cli/{preset}")
    def cli_status(preset: str) -> dict[str, Any]:
        from encomm_synapse.llm.cli import INSTALL, login_status

        if preset not in INSTALL:
            raise HTTPException(status_code=404, detail="unknown CLI")
        result = login_status(preset)
        if result.get("connected") is True and is_account_preset(preset):
            sync_account(preset, config_dir, connected=True)
        return result

    @app.get("/api/llm/cli/{preset}/models")
    def cli_models(preset: str) -> dict[str, list[str]]:
        from encomm_synapse.llm.cli import INSTALL
        from encomm_synapse.llm.cli import models as list_cli_models

        if preset not in INSTALL:
            raise HTTPException(status_code=404, detail="unknown CLI")
        try:
            return {"models": list_cli_models(preset)}
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=502, detail="model discovery failed") from exc

    @app.post("/api/llm/cli/{preset}/refresh")
    def cli_refresh(preset: str) -> dict[str, Any]:
        from encomm_synapse.llm.cli import INSTALL
        from encomm_synapse.llm.cli import models as list_cli_models

        if preset not in INSTALL or not is_account_preset(preset):
            raise HTTPException(status_code=404, detail="unknown CLI")
        names = list_cli_models(preset)
        added = sync_account(preset, config_dir)
        # The models a CLI lists depend on its version, so Refresh also says whether a
        # newer version (with newer models) exists. This is the user's own action.
        return {"models": names, "changed": added, "version": version_info(preset)}

    def version_info(preset: str) -> dict[str, Any]:
        from encomm_synapse.llm import install
        from encomm_synapse.llm.cli import installed_version, newer

        current = installed_version(preset)
        latest = install.latest_version(preset)
        is_managed = install.managed(preset, config_dir)
        return {
            "installed": current,
            "latest": latest,
            "update_available": newer(latest, current),
            "managed": is_managed,
            # Always the SYNAPSE prefix: for a copy installed elsewhere SYNAPSE installs
            # its own current copy (which it then prefers) instead of touching the other.
            "command": install.command(preset, config_dir, user_prefix=True),
            "hint": None if is_managed else install.UPDATE_HINTS[preset],
        }

    @app.post("/api/llm/cli/{preset}/version")
    def cli_version(preset: str) -> dict[str, Any]:
        from encomm_synapse.llm import install

        if preset not in install.PACKAGES:
            raise HTTPException(status_code=404, detail="unknown CLI")
        return version_info(preset)

    @app.post("/api/llm/cli/{preset}/login")
    def cli_login(preset: str) -> dict[str, Any]:
        from encomm_synapse.llm.cli import INSTALL, login

        if preset not in INSTALL:
            raise HTTPException(status_code=404, detail="unknown CLI")
        return login(preset, config_dir)

    @app.get("/api/llm/cli/{preset}/install")
    def cli_install_status(preset: str) -> dict[str, Any]:
        from encomm_synapse.llm import install

        if preset not in install.PACKAGES:
            raise HTTPException(status_code=404, detail="unknown CLI")
        prefer_prefix = preset in {"gemini", "qwen"}
        return {
            "npm_available": install.npm_executable() is not None,
            "command": install.command(preset, config_dir, user_prefix=prefer_prefix),
            "user_prefix": prefer_prefix,
            **install.progress(preset, config_dir),
        }

    @app.post("/api/llm/cli/{preset}/install")
    def cli_install(preset: str, body: dict[str, Any]) -> dict[str, Any]:
        from encomm_synapse.llm import install

        if preset not in install.PACKAGES:
            raise HTTPException(status_code=404, detail="unknown CLI")
        resolved = config_dir.resolve()
        if any(
            resolved.is_relative_to(Path(project.path).resolve()) for project in registry.list()
        ):
            raise HTTPException(status_code=400, detail="configuration is inside a project")
        confirmed = body.get("confirmed_command")
        user_prefix = body.get("user_prefix", False)
        if not isinstance(confirmed, str) or not isinstance(user_prefix, bool):
            raise HTTPException(status_code=400, detail="explicit confirmation required")
        if preset in {"gemini", "qwen"} and not user_prefix:
            raise HTTPException(status_code=400, detail="SYNAPSE user prefix required")
        try:
            return install.start(preset, config_dir, confirmed, user_prefix=user_prefix)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="confirmation does not match") from exc

    @app.post("/api/llm/cli/{preset}/install/cancel")
    def cli_install_cancel(preset: str) -> dict[str, Any]:
        from encomm_synapse.llm import install

        if preset not in install.PACKAGES:
            raise HTTPException(status_code=404, detail="unknown CLI")
        return install.cancel(preset, config_dir)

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
            if provider.kind == "cli":
                complete(provider, "Reply briefly.", "Say OK.", 20, state=config_dir)
            else:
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
            if provider.kind == "cli":
                complete(provider, "Reply briefly.", "Say OK.", config.timeout_s, state=config_dir)
            else:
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
            unsafe_state = state_dir.resolve().is_relative_to(Path(project.path).resolve())
            if not unsafe_state and db_path(state_dir).is_file():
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
            resolved = Path(body.path).expanduser().resolve()
            warning = inspect_folder(resolved, config_dir)
            if warning is not None and (not warning.confirmable or not body.confirmed):
                return JSONResponse(
                    {"detail": warning.message, "confirmable": warning.confirmable}, status_code=409
                )
            project = registry.add(resolved)
        except (OSError, ValueError) as exc:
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

    @app.post("/api/projects/{project_id}/retry")
    def retry_project(project_id: str) -> JSONResponse:
        project = registry.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="unknown project")
        root = Path(project.path).resolve()
        if (config_dir / project.id).resolve().is_relative_to(root) or root.is_relative_to(
            config_dir.resolve()
        ):
            raise HTTPException(
                status_code=400, detail="state directory must be outside the project"
            )
        _mount(project)
        with lock:
            runtime = _runtime_for(project)
            if runtime.status == "indexing":
                return JSONResponse({"id": project.id, "status": "indexing"}, status_code=202)
            runtime.status = "indexing"
            runtime.error = None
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
        push(home / "Documents", "Documents")
        return roots

    @app.get("/api/fs/check")
    def fs_check(path: str) -> dict[str, object]:
        try:
            warning = inspect_folder(Path(path), config_dir)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "message": warning.message if warning else "This folder looks like a project.",
            "confirmable": warning.confirmable if warning else False,
            "warning": warning is not None,
        }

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
                    "is_project": looks_like_project(entry, max_entries=250),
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
