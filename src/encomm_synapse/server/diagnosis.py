"""Background diagnosis and per-project HTTP endpoints."""

from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse

from encomm_synapse.analysis import current_test_state
from encomm_synapse.diagnosis.consensus import SYSTEM_RULES, diagnose
from encomm_synapse.diagnosis.context import project_instructions
from encomm_synapse.llm.config import load_config, redact, secrets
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

    def start(self, *, keep_work: bool = False) -> str:
        if self.state.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("diagnosis state directory must be outside the target")
        if (self.config_dir or default_config_dir()).resolve().is_relative_to(self.root.resolve()):
            raise ValueError("LLM configuration directory must be outside the target")
        config = load_config(self.config_dir)
        if not config.roles.a:
            raise ValueError("roles.a must name a configured provider")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("a diagnosis is already running")
            identifier = uuid.uuid4().hex[:16]

            def work() -> None:
                try:
                    diagnose(
                        self.root, self.state, config, diagnosis_id=identifier, keep_work=keep_work
                    )
                except Exception as exc:
                    message = redact(str(exc), secrets(config))
                    failure = {"id": identifier, "status": "error", "error": message}
                    directory = self.state / "diagnosis" / identifier
                    directory.mkdir(parents=True, exist_ok=True)
                    (directory / "result.json").write_text(
                        json.dumps(failure, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                        newline="\n",
                    )
                    with Store(db_path(self.state)) as store:
                        store.append_event("diagnosis.finished", failure)

            self._thread = threading.Thread(
                target=work, name=f"synapse-diagnosis-{identifier}", daemon=True
            )
            self._thread.start()
        return identifier

    def auto_after_tests(self) -> None:
        try:
            config = load_config(self.config_dir)
            failures = sorted(
                str(item["test_id"]) for item in current_test_state(self.state).failures
            )
            if not config.auto_diagnose or not failures:
                return
            if any(result.get("failure_ids") == failures for result in self.results()):
                return
            self.start()
        except (OSError, ValueError, RuntimeError):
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

    @app.post("/api/diagnose")
    def start_diagnosis() -> JSONResponse:
        try:
            identifier = service.start()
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
