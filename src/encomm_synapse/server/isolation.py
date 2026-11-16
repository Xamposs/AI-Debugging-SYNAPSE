"""Project-level isolation controls and bounded background execution."""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from encomm_synapse.isolate import isolate
from encomm_synapse.paths import db_path
from encomm_synapse.problems import problems
from encomm_synapse.runner.adapters import load_config
from encomm_synapse.runner.run import run_lock_held
from encomm_synapse.store import Store


class IsolationConfig(BaseModel):
    auto_isolate: bool = True
    max_runs: int = Field(default=16, ge=3, le=16)


class IsolationService:
    def __init__(self, root: Path, state: Path, config_dir: Path | None = None) -> None:
        self.root = root
        self.state = state
        self.config_dir = config_dir
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def config(self) -> IsolationConfig:
        try:
            return IsolationConfig.model_validate_json(
                (self.state / "isolate.json").read_text("utf-8")
            )
        except (OSError, ValueError):
            return IsolationConfig()

    def set_config(self, config: IsolationConfig) -> None:
        if self.state.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("state directory must be outside target")
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "isolate.json").write_text(
            config.model_dump_json() + "\n", encoding="utf-8", newline="\n"
        )

    def start(self, problem_id: str) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("isolation already running")
            if run_lock_held(self.state, load_config(self.state).timeout_s):
                raise RuntimeError("a test run is already active")
            if not any(
                item["id"] == problem_id and item["kind"] == "regression"
                for item in problems(self.state, self.root)
            ):
                raise ValueError("unknown regression problem")
            selected = next(
                item for item in problems(self.state, self.root) if item["id"] == problem_id
            )
            introduced = selected["tests"][0].get("introduced_in") if selected["tests"] else None
            thread = threading.Thread(
                target=self._run, args=(problem_id, introduced), daemon=True, name="synapse-isolate"
            )
            self._thread = thread
            thread.start()

    def _run(self, problem_id: str, introduced: str | None) -> None:
        try:
            isolate(
                self.root,
                self.state,
                problem_id,
                budget=self.config().max_runs,
                config_dir=self.config_dir,
            )
        except (OSError, RuntimeError, ValueError):
            with Store(db_path(self.state)) as store:
                store.append_event(
                    "culprit.isolated",
                    {
                        "problem_id": problem_id,
                        "introduced_in": introduced,
                        "proven": False,
                        "error": "isolation could not complete",
                    },
                )

    def auto_after_tests(self) -> None:
        if not self.config().auto_isolate:
            return
        with Store(db_path(self.state)) as store:
            events = store.events_since(0)
        tried = {
            (event.payload.get("problem_id"), event.payload.get("introduced_in"))
            for event in events
            if event.type == "culprit.isolated"
        }
        for problem in problems(self.state, self.root):
            if problem["kind"] != "regression" or not problem["tests"]:
                continue
            introduced = problem["tests"][0].get("introduced_in")
            if (problem["id"], introduced) in tried:
                continue
            with contextlib.suppress(RuntimeError, ValueError):
                self.start(problem["id"])
                with self._lock:
                    thread = self._thread
                if thread is not None:
                    thread.join()
            return


def install_isolation_api(app: FastAPI, service: IsolationService) -> None:
    @app.get("/api/isolation/config")
    def get_config() -> dict[str, Any]:
        return service.config().model_dump()

    @app.put("/api/isolation/config")
    def put_config(body: IsolationConfig) -> dict[str, Any]:
        try:
            service.set_config(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return body.model_dump()

    @app.post("/api/problems/{problem_id}/isolate")
    def start_isolation(problem_id: str) -> JSONResponse:
        try:
            service.start(problem_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse({"status": "started", "problem_id": problem_id}, status_code=202)
