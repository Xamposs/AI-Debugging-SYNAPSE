"""Background diagnosis and per-project HTTP endpoints."""

from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse

from encomm_synapse.diagnosis.consensus import SYSTEM_RULES, diagnose
from encomm_synapse.diagnosis.context import project_instructions
from encomm_synapse.llm.config import load_config, mode_options, redact, secrets, select_mode
from encomm_synapse.llm.project_ai import ProjectAI, resolve_project_ai, save_project_ai
from encomm_synapse.paths import db_path, default_config_dir
from encomm_synapse.store import Store


class DiagnosisService:
    """Own one background diagnosis for a project."""

    def __init__(self, root: Path, state: Path, config_dir: Path | None = None) -> None:
        self.root, self.state, self.config_dir = root, state, config_dir
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def results(self) -> list[dict[str, Any]]:
        base = self.state / "diagnosis"
        results: list[dict[str, Any]] = []
        if not base.is_dir():
            return results
        for path in sorted(
            base.glob("*/result.json"), key=lambda item: item.stat().st_mtime, reverse=True
        ):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(payload, dict):
                results.append(payload)
        return results

    def start(
        self,
        *,
        keep_work: bool = False,
        problem_id: str | None = None,
        automatic: bool = False,
        mode: str | None = None,
    ) -> str:
        if self.state.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("diagnosis state directory must be outside the target")
        if (self.config_dir or default_config_dir()).resolve().is_relative_to(self.root.resolve()):
            raise ValueError("LLM configuration directory must be outside the target")
        config, _ = resolve_project_ai(load_config(self.config_dir), self.state)
        if not config.roles.a:
            raise ValueError("roles.a must name a configured provider")
        select_mode(config, mode)
        if problem_id is not None:
            from encomm_synapse.problems import problems

            if not any(item["id"] == problem_id for item in problems(self.state, self.root)):
                raise LookupError("unknown problem")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("a diagnosis is already running")
            identifier = uuid.uuid4().hex[:16]

            def work() -> None:
                try:
                    diagnose(
                        self.root,
                        self.state,
                        config,
                        diagnosis_id=identifier,
                        keep_work=keep_work,
                        **({"mode": mode} if mode is not None else {}),
                        **({"problem_id": problem_id} if problem_id is not None else {}),
                    )
                except Exception as exc:
                    message = redact(str(exc), secrets(config))
                    failure = {
                        "id": identifier,
                        "status": "error",
                        "error": message,
                        "problem_id": problem_id,
                    }
                    directory = self.state / "diagnosis" / identifier
                    directory.mkdir(parents=True, exist_ok=True)
                    (directory / "result.json").write_text(
                        json.dumps(failure, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                        newline="\n",
                    )
                    with Store(db_path(self.state)) as store:
                        store.append_event("diagnosis.finished", failure)
                finally:
                    if config.auto_diagnose:
                        running = threading.current_thread()

                        def advance() -> None:
                            running.join()
                            self.auto_after_tests()

                        threading.Thread(
                            target=advance, name="synapse-auto-next", daemon=True
                        ).start()

            if automatic:
                with Store(db_path(self.state)) as store:
                    store.append_event(
                        "diagnosis.auto.started", {"problem_id": problem_id, "id": identifier}
                    )
            self._thread = threading.Thread(
                target=work, name=f"synapse-diagnosis-{identifier}", daemon=True
            )
            self._thread.start()
        return identifier

    def auto_after_tests(self) -> None:
        try:
            from encomm_synapse.problems import problems

            config = load_config(self.config_dir)
            if not config.auto_diagnose:
                return
            results = self.results()
            with Store(db_path(self.state)) as store:
                attempted = {
                    event.payload.get("problem_id")
                    for event in store.events_since(0)
                    if event.type == "diagnosis.auto.started"
                }
            for problem in problems(self.state, self.root):
                if problem["kind"] not in {"regression", "new_test"} or problem["id"] in attempted:
                    continue
                ids = sorted(str(item["test_id"]) for item in problem["tests"])
                if any(
                    result.get("problem_id") == problem["id"]
                    or (not result.get("problem_id") and result.get("failure_ids") == ids)
                    for result in results
                ):
                    continue
                self.start(problem_id=problem["id"], automatic=True)
                return
        except (OSError, ValueError, RuntimeError, LookupError):
            return


def install_diagnosis_api(app: FastAPI, service: DiagnosisService) -> None:
    """Install diagnosis routes under the existing origin/host guard."""

    def directory(identifier: str) -> Path:
        if re.fullmatch(r"[0-9a-f]{16}", identifier) is None:
            raise HTTPException(status_code=404, detail="unknown diagnosis")
        result = service.state / "diagnosis" / identifier
        if not result.is_dir():
            raise HTTPException(status_code=404, detail="unknown diagnosis")
        return result

    @app.get("/api/ai")
    def get_ai() -> dict[str, Any]:
        central = load_config(service.config_dir)
        error = None
        try:
            config, using_default = resolve_project_ai(central, service.state)
        except (OSError, ValueError):
            config, using_default = central, True
            error = "The saved project choice refers to an unavailable model. Choose models again."
        try:
            selected = select_mode(config)
        except ValueError:
            selected = None
        hidden = secrets(central)
        return {
            "using_default": using_default,
            "mode": selected,
            "roles": {
                role: redact(name, hidden) if name else None
                for role, name in config.roles.model_dump().items()
            },
            "models": [
                {
                    "id": redact(name, hidden),
                    "model": redact(provider.model, hidden),
                    "provider": redact(
                        (
                            {
                                "codex": "Codex",
                                "claude": "Claude",
                                "gemini": "Gemini",
                                "qwen": "Qwen",
                            }.get(provider.cli, provider.cli)
                            if provider.cli
                            else (urlsplit(provider.base_url).hostname or provider.kind)
                        ),
                        hidden,
                    ),
                }
                for name, provider in central.providers.items()
            ],
            "favorites": [redact(name, hidden) for name in central.favorites],
            "modes": mode_options(config),
            "error": error,
        }

    @app.put("/api/ai")
    def put_ai(body: dict[str, Any]) -> dict[str, Any]:
        if service.state.resolve().is_relative_to(service.root.resolve()):
            raise HTTPException(
                status_code=400, detail="state directory must be outside the project"
            )
        try:
            if body == {"use_default": True}:
                (service.state / "ai.json").unlink(missing_ok=True)
            else:
                choice = ProjectAI.model_validate(body)
                save_project_ai(service.state, choice, load_config(service.config_dir))
            return get_ai()
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="invalid model reference or mode") from exc

    @app.post("/api/diagnose")
    def start_diagnosis(body: dict[str, Any] | None = None) -> JSONResponse:
        try:
            problem_id = body.get("problem_id") if body else None
            if problem_id is not None and not isinstance(problem_id, str):
                raise ValueError("invalid problem id")
            mode = body.get("mode") if body else None
            if mode is not None and not isinstance(mode, str):
                raise ValueError("invalid diagnosis mode")
            identifier = (
                service.start(problem_id=problem_id)
                if mode is None
                else service.start(problem_id=problem_id, mode=mode)
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="unknown problem") from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="invalid LLM configuration or missing role a"
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse({"id": identifier}, status_code=202)

    @app.get("/api/diagnoses")
    def diagnoses() -> list[dict[str, Any]]:
        return service.results()

    @app.get("/api/diagnoses/rules")
    def diagnosis_rules() -> dict[str, str]:
        config = load_config(service.config_dir)
        rules = redact(config.rules, secrets(config))
        return {
            "rules": SYSTEM_RULES
            + ("\n\nUser rules\n" + rules if rules else "")
            + "\n\n"
            + redact(project_instructions(service.root), secrets(config))
        }

    @app.get("/api/diagnoses/modes")
    def diagnosis_modes() -> dict[str, Any]:
        config, _ = resolve_project_ai(load_config(service.config_dir), service.state)
        options = mode_options(config)
        try:
            default = select_mode(config)
        except ValueError:
            default = None
        return {"default": default, "modes": options}

    @app.get("/api/diagnoses/{identifier}")
    def diagnosis(identifier: str) -> dict[str, Any]:
        path = directory(identifier) / "result.json"
        if not path.is_file():
            return {"id": identifier, "status": "running"}
        payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return payload

    @app.get("/api/diagnoses/{identifier}/patch", response_class=PlainTextResponse)
    def patch(identifier: str) -> PlainTextResponse:
        path = directory(identifier) / "winner.patch"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="no patch")
        return PlainTextResponse(path.read_bytes().decode("utf-8"), media_type="text/x-diff")
