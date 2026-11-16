"""Read the historical run timeline from append-only events."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from encomm_synapse.paths import db_path
from encomm_synapse.store import Store


def run_history(state: Path, limit: int = 50) -> list[dict[str, Any]]:
    """Return newest runs with their recorded problem snapshots and preceding changes."""
    if limit <= 0:
        return []
    with Store(db_path(state)) as store:
        events = store.events_since(0)
    pending: list[dict[str, Any]] = []
    runs: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for event in events:
        payload = event.payload
        if event.type == "node.changed":
            pending.extend(
                {**change, "seq": event.seq, "ts": event.ts}
                for change in payload.get("changes", [])
                if isinstance(change, dict)
            )
        elif event.type == "test.run.started":
            run_id = payload.get("run_id")
            if not isinstance(run_id, str):
                continue
            runs[run_id] = {
                "run_id": run_id,
                "started_at": event.ts,
                "trigger": payload.get("trigger"),
                "changes": pending,
            }
            pending = []
        elif event.type == "test.run.finished":
            run_id = payload.get("run_id")
            if not isinstance(run_id, str):
                continue
            run = runs.setdefault(run_id, {"run_id": run_id, "changes": []})
            run.update(
                {
                    "seq": event.seq,
                    "finished_at": event.ts,
                    "totals": payload.get("totals", {}),
                    "error": payload.get("error"),
                    "problems_count": None,
                    "problems": [],
                    "failures": [],
                    "flaky": [],
                }
            )
            ordered.append(run)
        elif event.type == "problems.updated":
            run_id = payload.get("run_id")
            if not isinstance(run_id, str) or run_id not in runs:
                continue
            group = payload.get("problems") or []
            flaky = payload.get("flaky") or []
            run = runs[run_id]
            run["problems"] = group
            run["problems_count"] = len(group)
            run["failures"] = [failure for problem in group for failure in problem.get("tests", [])]
            run["flaky"] = flaky
    return list(reversed(ordered[-min(limit, 500) :]))
