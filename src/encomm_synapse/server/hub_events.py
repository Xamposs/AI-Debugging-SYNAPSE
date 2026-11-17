"""Hub-wide notification stream and user preferences."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from encomm_synapse.paths import db_path
from encomm_synapse.problems import problems
from encomm_synapse.projects import ProjectRegistry
from encomm_synapse.server.security import guard_websocket
from encomm_synapse.store import STORE_TIMEOUT, Store


class NotificationSettings(BaseModel):
    regression: bool = True
    static: bool = True
    runtime: bool = True
    diagnosis: bool = True


def _settings(config: Path) -> NotificationSettings:
    try:
        return NotificationSettings.model_validate_json(
            (config / "notifications.json").read_text("utf-8")
        )
    except (OSError, ValueError):
        return NotificationSettings()


def _id(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _messages(event_type: str, payload: dict[str, Any], seen: set[str]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    if event_type == "problems.updated":
        current = {str(item["id"]) for item in payload.get("problems", [])}
        for item in payload.get("problems", []):
            if str(item["id"]) not in seen and item.get("kind") in {"regression", "new_test"}:
                output.append(
                    {
                        "kind": "regression",
                        "text": f"New {item['kind'].replace('_', ' ')}",
                        "problem_id": item["id"],
                    }
                )
        seen.clear()
        seen.update(current)
    elif event_type == "checks.finished":
        for result in payload.get("checkers", {}).values():
            for row in result.get("new", []):
                if row.get("severity") != "error":
                    continue
                key = "static:" + "|".join(
                    str(row.get(field) or "") for field in ("checker", "path", "code", "message")
                )
                output.append(
                    {
                        "kind": "static",
                        "text": str(row.get("message") or "New static error"),
                        "problem_id": _id(key),
                    }
                )
    elif event_type == "runtime.error":
        signature = str(payload.get("signature", ""))
        output.append(
            {
                "kind": "runtime",
                "text": str(payload.get("message") or "New runtime error"),
                "problem_id": _id("runtime:" + signature),
            }
        )
    elif event_type == "diagnosis.finished":
        sentences = {
            "agreed_verified": (
                "Both models found the same cause and the patch makes the failing tests pass."
            ),
            "verified": "A patch makes the failing tests pass.",
            "agreed_unverified": "Both models blame the same code, but no patch was proven.",
            "majority_unverified": "Two of three models blame the same code; no patch was proven.",
            "unverified": "No patch could be proven.",
            "arbitrated": f"The models disagreed; the arbiter chose {payload.get('winner')}.",
            "disagreed": "The models disagreed and there is no arbiter.",
            "error": "Diagnosis failed.",
        }
        output.append(
            {
                "kind": "diagnosis",
                "text": sentences.get(
                    str(payload.get("status")),
                    "Diagnosis finished: " + str(payload.get("status", "unknown")),
                ),
                "problem_id": payload.get("problem_id"),
            }
        )
    for item in output:
        item["text"] = " ".join(str(item["text"]).split())[:200]
    return output


def install_hub_events(
    app: FastAPI, config: Path, registry: ProjectRegistry, hosts: list[str]
) -> None:
    @app.get("/api/hub/notifications")
    def get_settings() -> dict[str, bool]:
        return _settings(config).model_dump()

    @app.put("/api/hub/notifications")
    def put_settings(body: NotificationSettings) -> dict[str, bool]:
        resolved = config.resolve()
        if any(
            resolved.is_relative_to(Path(project.path).resolve()) for project in registry.list()
        ):
            raise HTTPException(
                status_code=400, detail="configuration must be outside every project"
            )
        config.mkdir(parents=True, exist_ok=True)
        (config / "notifications.json").write_text(
            body.model_dump_json() + "\n", encoding="utf-8", newline="\n"
        )
        return body.model_dump()

    @app.websocket("/api/hub/events")
    async def events(websocket: WebSocket) -> None:
        if websocket.headers.get("sec-fetch-site") == "cross-site" or not await guard_websocket(
            websocket, hosts
        ):
            with contextlib.suppress(RuntimeError):
                await websocket.close(code=1008)
            return
        await websocket.accept()
        cursors: dict[str, int] = {}
        known: dict[str, set[str]] = {}
        counts: dict[str, int] = {}
        last_count = -1

        def poll() -> tuple[int, list[dict[str, Any]]]:
            nonlocal counts, cursors, known
            current_projects = registry.list()
            active_ids = {project.id for project in current_projects}
            counts = {key: value for key, value in counts.items() if key in active_ids}
            cursors = {key: value for key, value in cursors.items() if key in active_ids}
            known = {key: value for key, value in known.items() if key in active_ids}
            outgoing: list[dict[str, Any]] = []
            settings = _settings(config).model_dump()
            for project in current_projects:
                state = config / project.id
                if not db_path(state).is_file():
                    continue
                try:
                    with Store(db_path(state), timeout=1.0) as store:
                        if project.id not in cursors:
                            cursors[project.id] = store.latest_seq()
                            prior = store.latest_event("problems.updated")
                            known[project.id] = (
                                {str(item["id"]) for item in prior.payload.get("problems", [])}
                                if prior
                                else set()
                            )
                        pending = store.events_since(cursors[project.id])
                    update_count = project.id not in counts
                    for event in pending:
                        cursors[project.id] = event.seq
                        update_count |= event.type in {
                            "problems.updated",
                            "checks.finished",
                            "runtime.error",
                        }
                        payload = dict(event.payload)
                        if event.type == "diagnosis.finished":
                            diagnosis_id = str(payload.get("id", ""))
                            if len(diagnosis_id) == 16 and diagnosis_id.isalnum():
                                result_file = state / "diagnosis" / diagnosis_id / "result.json"
                                with contextlib.suppress(OSError, ValueError):
                                    result = json.loads(result_file.read_text("utf-8"))
                                    payload["problem_id"] = result.get("problem_id")
                        for message in _messages(event.type, payload, known[project.id]):
                            if settings[message["kind"]]:
                                outgoing.append(
                                    {
                                        **message,
                                        "type": event.type,
                                        "project_id": project.id,
                                        "project_name": project.name,
                                        "seq": event.seq,
                                    }
                                )
                    if update_count:
                        counts[project.id] = len(problems(state, Path(project.path)))
                except (OSError, ValueError, sqlite3.Error):
                    continue
            total = sum(counts.values())
            return total, outgoing

        try:
            while True:
                token = STORE_TIMEOUT.set(1.0)
                try:
                    total, outgoing = await asyncio.to_thread(poll)
                finally:
                    STORE_TIMEOUT.reset(token)
                if total != last_count:
                    await websocket.send_json({"type": "count", "count": total})
                    last_count = total
                for message in outgoing:
                    await websocket.send_json(message)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
        except (WebSocketDisconnect, RuntimeError):
            return
