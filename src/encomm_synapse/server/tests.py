"""Background test runs, configuration and results for one mounted project."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from encomm_synapse.analysis import current_test_state, select_tests
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import (
    Adapter,
    TestConfig,
    auto_run_enabled,
    detect_adapter,
    detect_adapters,
    load_config,
    save_config,
)
from encomm_synapse.runner.junit import parse_junit
from encomm_synapse.runner.run import (
    RUN_BUSY,
    RunBusyError,
    TestRunner,
    resolve_test_id,
    run_lock_held,
)
from encomm_synapse.store import Store

AUTO_RUN_DELAY_S = 2.0
MAX_AUTO_TESTS = 300


class RunBusy(Exception):
    """Another run of this project is already active."""


class NoAdapter(Exception):
    """No test runner could be configured or detected."""


class UpdateConfig(BaseModel):
    """Body of ``PUT /api/tests/config``.

    ``command`` may be omitted to keep the current command; an explicit ``null`` removes it.
    """

    command: list[str] | None = None
    auto_run: bool | None = None
    manual_limit_s: float | None = Field(default=None, gt=0)


class TestService:
    """Owns the single background run of one project and its auto-run debounce."""

    __test__ = False

    def __init__(self, root: Path, state_dir: Path) -> None:
        self.root = root.resolve()
        self.state_dir = state_dir
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._run_id: str | None = None
        self._trigger: str | None = None
        self._started_at: float | None = None
        self._selection: list[str] | None = None
        self._runner: TestRunner | None = None
        self._timer: threading.Timer | None = None
        self._pending_after = False
        self._pending_ids: set[str] = set()
        self.on_finished: Callable[[], None] | None = None

    # -- configuration ---------------------------------------------------

    def config(self) -> TestConfig:
        """Return the current per-project configuration."""
        return load_config(self.state_dir)

    def set_config(self, config: TestConfig) -> None:
        """Persist ``config`` and return it."""
        save_config(self.state_dir, config)

    def adapter(self) -> Adapter | None:
        """Return the adapter that a run started now would use."""
        return detect_adapter(self.root, self.config())

    def auto_run(self) -> bool:
        """Return the effective auto-run flag for this project."""
        return auto_run_enabled(self.config(), self.adapter())

    # -- status and results ----------------------------------------------

    def status(self) -> dict[str, Any]:
        """Return the payload of ``GET /api/tests/status``."""
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            run_id = self._run_id if running else None
            selection = list(self._selection) if running and self._selection else None
            runner = self._runner if running else None
            trigger = self._trigger if running else None
            started_at = self._started_at if running else None
        config = self.config()
        adapter = self.adapter()
        adapters = detect_adapters(self.root, config)
        tests_now = current_test_state(self.state_dir)
        from encomm_synapse.triage import triage_failures

        triaged = triage_failures(self.state_dir, self.root)
        with Store(db_path(self.state_dir)) as store:
            coverage_tests, coverage_nodes = store.coverage_counts()
            last = store.latest_event("test.run.finished")
            changed = any(
                event.type == "node.changed"
                for event in store.events_since(last.seq if last is not None else 0)
            )
        progress = runner.progress() if runner is not None else None
        if running and progress is None and started_at is not None:
            progress = {
                "run_id": run_id,
                "done": 0,
                "total": None,
                "current": None,
                "elapsed_ms": int((time.monotonic() - started_at) * 1000),
                "cancelling": runner._cancelled.is_set() if runner is not None else False,
            }
        return {
            "running": running,
            "run_id": run_id,
            "trigger": trigger,
            "adapter": adapter.name if adapter is not None else None,
            "adapters": [
                {"name": item.name, "mode": item.mode, "available": item.available}
                for item in adapters
            ],
            "command": list(adapter.command) if adapter is not None else None,
            "auto_run": auto_run_enabled(config, adapter),
            "manual_limit_s": config.manual_limit_s,
            "auto_limit_s": config.timeout_s,
            "selection": selection,
            "coverage_tests": coverage_tests,
            "coverage_nodes": coverage_nodes,
            "failing": sum(1 for item in triaged if item["triage"] != "flaky"),
            "known_tests": tests_now.known_tests,
            "recent_changes": changed,
            "affected_available": bool(self.selected("affected")),
            "failed_available": bool(self.selected("failed")),
            "last_run": self.last_run(),
            "last_full_run": self.last_full_run(),
            "progress": progress,
        }

    def failures(self) -> list[dict[str, Any]]:
        """Return the current failures: the stored detail of every failing test."""
        from encomm_synapse.triage import triage_failures

        return triage_failures(self.state_dir, self.root)

    def last_run(self) -> dict[str, Any] | None:
        """Return the payload of the newest ``test.run.finished`` event."""
        with Store(db_path(self.state_dir)) as store:
            event = store.latest_event("test.run.finished")
        return {**event.payload, "finished_at": event.ts} if event is not None else None

    def last_full_run(self) -> dict[str, Any] | None:
        with Store(db_path(self.state_dir)) as store:
            rows = store._db().execute(
                "SELECT ts, payload FROM events WHERE type = ? ORDER BY seq DESC",
                ("test.run.finished",),
            )
            for row in rows:
                payload = json.loads(row["payload"])
                if (
                    payload.get("trigger") in {"manual", "full", "map"}
                    and not payload.get("selection")
                    and not payload.get("cancelled")
                ):
                    return {**payload, "finished_at": row["ts"]}
        return None

    def selected(self, kind: str) -> list[str]:
        with Store(db_path(self.state_dir)) as store:
            if kind == "failed":
                return sorted(
                    test_id
                    for test_id, status in store.test_statuses().items()
                    if status in {"failed", "error"}
                )
            last = store.latest_event("test.run.finished")
            events = store.events_since(last.seq if last is not None else 0)
        changed = sorted(
            {
                str(change["id"])
                for event in events
                if event.type == "node.changed"
                for change in event.payload.get("changes", [])
                if isinstance(change, dict) and isinstance(change.get("id"), str)
            }
        )
        return select_tests(self.state_dir, changed).test_ids if changed else []

    def results(self, run_id: str | None = None) -> list[dict[str, Any]]:
        """Return the ``test.result`` payloads of ``run_id`` (default: the last run)."""
        if run_id is None:
            last = self.last_run()
            run_id = last.get("run_id") if last is not None else None
        if not isinstance(run_id, str):
            return []
        with Store(db_path(self.state_dir)) as store:
            events = store.events_since(0)
        return [
            event.payload
            for event in events
            if event.type == "test.result" and event.payload.get("run_id") == run_id
        ]

    def list_tests(self, status: str = "", query: str = "") -> list[dict[str, Any]]:
        """Return last known statuses and available durations for each test."""
        with Store(db_path(self.state_dir)) as store:
            rows = list(
                store._db().execute(
                    "SELECT test_id, status, run_id, finished_at, detail "
                    "FROM test_status ORDER BY test_id"
                )
            )
            nodes = store.nodes()
        files = {node.path for node in nodes if node.kind == "file"}
        ids = {node.id for node in nodes}
        durations: dict[tuple[str, str], float] = {}
        for run_id in {str(row["run_id"]) for row in rows}:
            if not all(c in "0123456789abcdef" for c in run_id):
                continue
            try:
                cases = parse_junit(self.state_dir / f"junit-{run_id}.xml")
            except (OSError, ValueError, ET.ParseError):
                continue
            for case in cases:
                test_id, _ = resolve_test_id(case.classname, case.name, files, ids)
                durations[(run_id, test_id)] = case.time_s

        def duration(row: Any) -> float | None:
            if row["detail"]:
                try:
                    value = json.loads(row["detail"]).get("duration_s")
                    if isinstance(value, (int, float)):
                        return float(value)
                except (ValueError, AttributeError):
                    pass
            return durations.get((row["run_id"], row["test_id"]))

        return [
            {
                "test_id": row["test_id"],
                "status": row["status"],
                "finished_at": row["finished_at"],
                "duration_s": duration(row),
            }
            for row in rows
            if (
                not status
                or row["status"] == status
                or status == "failed"
                and row["status"] == "error"
            )
            and query.casefold() in row["test_id"].casefold()
        ]

    # -- runs ------------------------------------------------------------

    def start(self, trigger: str = "manual", selection: list[str] | None = None) -> str:
        """Start one background run and return its id."""
        if run_lock_held(self.state_dir, self.config().timeout_s):
            raise RunBusy(RUN_BUSY)
        adapters = detect_adapters(self.root, self.config())
        if not adapters:
            raise NoAdapter("no test runner detected; set a command")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RunBusy(RUN_BUSY)
            run_id = uuid.uuid4().hex[:16]
            chosen = list(selection) if selection else None
            runner = TestRunner(self.root, self.state_dir)
            thread = threading.Thread(
                target=self._work,
                args=(trigger, run_id, chosen, runner),
                name=f"synapse-tests-{run_id}",
                daemon=True,
            )
            self._thread = thread
            self._run_id = run_id
            self._trigger = trigger
            self._started_at = time.monotonic()
            self._selection = chosen
            self._runner = runner
            thread.start()
        return run_id

    def _work(
        self, trigger: str, run_id: str, selection: list[str] | None, runner: TestRunner
    ) -> None:
        pending = False
        try:
            try:
                runner.run(trigger=trigger, run_id=run_id, selection=selection)
                if self.on_finished is not None and not runner._cancelled.is_set():
                    self.on_finished()
            except RunBusyError:
                if trigger == "auto" and selection:
                    with self._lock:
                        self._pending_ids.update(selection)
                        self._pending_after = True
                self._append(
                    "test.run.busy",
                    {"run_id": run_id, "trigger": trigger, "reason": RUN_BUSY},
                )
        finally:
            with self._lock:
                self._thread = None
                self._run_id = None
                self._trigger = None
                self._started_at = None
                self._selection = None
                self._runner = None
                pending = self._pending_after
                self._pending_after = False
        if pending and self.auto_run():
            self._auto_run_now()

    # -- auto-run --------------------------------------------------------

    def notify_change(self, changed: list[str] | None = None) -> None:
        """Schedule an automatic run two seconds after the last watched change."""
        if not self.auto_run():
            return
        with self._lock:
            if changed:
                self._pending_ids.update(changed)
            if self._timer is not None:
                self._timer.cancel()
            timer = threading.Timer(AUTO_RUN_DELAY_S, self._auto_fire)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _auto_fire(self) -> None:
        with self._lock:
            self._timer = None
            busy = self._thread is not None and self._thread.is_alive()
            if busy:
                self._pending_after = True
                return
        self._auto_run_now()

    def _auto_run_now(self) -> None:
        if not self.auto_run():
            with self._lock:
                self._pending_ids.clear()
            return
        with self._lock:
            changed = sorted(self._pending_ids)
            self._pending_ids.clear()
        if not changed:
            return
        selection = select_tests(self.state_dir, changed)
        if len(selection.test_ids) > MAX_AUTO_TESTS:
            self._append(
                "test.selection.skipped",
                {
                    "count": len(selection.test_ids),
                    "source": selection.source,
                    "reason": "too many tests; run manually",
                },
            )
            return
        if not selection.test_ids:
            return
        try:
            self.start(trigger="auto", selection=selection.test_ids)
        except NoAdapter:
            return
        except RunBusy:
            with self._lock:
                self._pending_ids.update(changed)
                self._pending_after = self._thread is not None and self._thread.is_alive()
                if not self._pending_after:
                    timer = threading.Timer(AUTO_RUN_DELAY_S, self._auto_fire)
                    timer.daemon = True
                    self._timer = timer
                    timer.start()

    def _append(self, event_type: str, payload: dict[str, Any]) -> None:
        with Store(db_path(self.state_dir)) as store:
            store.append_event(event_type, payload)

    def stop(self) -> None:
        """Cancel pending automatic work and any active test process tree."""
        with self._lock:
            timer, self._timer = self._timer, None
            runner = self._runner
            self._pending_after = False
            self._pending_ids.clear()
        if timer is not None:
            timer.cancel()
        if runner is not None:
            runner.cancel()

    def cancel(self) -> bool:
        with self._lock:
            runner = self._runner
        if runner is None:
            return False
        runner._cancelled.set()
        threading.Thread(target=runner.cancel, name="synapse-test-cancel", daemon=True).start()
        return True


def update_config(service: TestService, body: UpdateConfig) -> dict[str, Any]:
    """Apply a ``PUT /api/tests/config`` body and return the new status."""
    current = service.config()
    command = body.command if "command" in body.model_fields_set else current.command
    auto_run = body.auto_run if body.auto_run is not None else current.auto_run
    manual_limit_s = (
        body.manual_limit_s if "manual_limit_s" in body.model_fields_set else current.manual_limit_s
    )
    service.set_config(
        TestConfig(
            command=command,
            auto_run=auto_run,
            timeout_s=current.timeout_s,
            rerun_failed=current.rerun_failed,
            manual_limit_s=manual_limit_s,
        )
    )
    return service.status()


def install_test_api(app: FastAPI, service: TestService) -> None:
    """Register the test endpoints on ``app`` (also under a hub mount)."""

    @app.post("/api/tests/run")
    def run_tests(trigger: str = "manual") -> JSONResponse:
        if trigger not in {"manual", "full", "map", "affected", "failed"}:
            raise HTTPException(status_code=400, detail="unknown test selection")
        selection = service.selected(trigger) if trigger in {"affected", "failed"} else None
        if selection == []:
            raise HTTPException(status_code=400, detail=f"no {trigger} tests to run")
        try:
            run_id = service.start(trigger, selection)
        except NoAdapter as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RunBusy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse({"run_id": run_id}, status_code=202)

    @app.post("/api/tests/cancel")
    async def cancel_tests() -> JSONResponse:
        if not await asyncio.to_thread(service.cancel):
            raise HTTPException(status_code=409, detail="no test run is active")
        return JSONResponse({"status": "cancelling"}, status_code=202)

    @app.get("/api/tests/status")
    def tests_status() -> dict[str, Any]:
        return service.status()

    @app.get("/api/tests/results")
    def tests_results(run_id: str | None = None) -> list[dict[str, Any]]:
        return service.results(run_id)

    @app.get("/api/tests/list")
    def tests_list(status: str = "", q: str = "") -> list[dict[str, Any]]:
        if status not in {"", "failed", "passed", "skipped"}:
            raise HTTPException(status_code=400, detail="unknown test status")
        return service.list_tests(status, q)

    @app.get("/api/tests/log")
    def tests_log() -> dict[str, str]:
        last = service.last_run()
        run_id = last.get("run_id") if last else None
        if (
            not isinstance(run_id, str)
            or not run_id
            or any(c not in "0123456789abcdef" for c in run_id)
        ):
            return {"text": ""}
        try:
            with (service.state_dir / f"test-{run_id}.log").open("rb") as stream:
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - 65536))
                return {"text": stream.read().decode("utf-8", "replace")}
        except OSError:
            return {"text": ""}

    @app.get("/api/tests/failures")
    def tests_failures() -> list[dict[str, Any]]:
        return service.failures()

    @app.put("/api/tests/config")
    def tests_config(body: UpdateConfig) -> dict[str, Any]:
        return update_config(service, body)
