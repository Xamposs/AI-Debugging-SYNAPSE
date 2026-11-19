"""The Live feed: recent events of a project as short sentences, newest first."""

from __future__ import annotations

import json
from typing import Any

from encomm_synapse.model import Event
from encomm_synapse.store import Store

FEED_LIMIT = 200
FEED_TYPES = (
    "node.changed",
    "test.run.finished",
    "checks.finished",
    "checks.baseline",
    "diagnosis.finished",
    "runtime.error",
    "culprit.isolated",
)
RUN_NAMES = {
    "manual": "Full suite",
    "full": "Full suite",
    "map": "Test map",
    "failed": "Failed tests",
    "affected": "Affected tests",
    "auto": "Affected tests (auto)",
    "agent": "Agent check",
}


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _run_text(payload: dict[str, Any]) -> tuple[str, str]:
    totals = payload.get("totals") if isinstance(payload.get("totals"), dict) else {}
    assert isinstance(totals, dict)
    tests = _count(totals.get("tests"))
    failed = _count(totals.get("failed")) + _count(totals.get("errors"))
    name = RUN_NAMES.get(str(payload.get("trigger") or ""), "Test run")
    if payload.get("cancelled"):
        return "warn", f"{name} cancelled after {tests} tests, {failed} failed"
    if payload.get("stopped") == "time_limit":
        return "warn", f"{name} stopped by its time limit after {tests} tests, {failed} failed"
    if payload.get("error") and not tests:
        message = str(payload["error"]).splitlines()[0][:160]
        return "error", f"{name} could not run: {message}"
    if failed:
        return "error", f"{name}: {failed} failed of {tests}"
    return "ok", f"{name} passed: {tests} tests"


def _row(event: Event) -> list[dict[str, Any]]:
    payload = event.payload
    base: dict[str, Any] = {"seq": event.seq, "ts": event.ts, "type": event.type}
    if event.type == "node.changed":
        changes = payload.get("changes")
        return [
            {**base, "kind": "change", "change": change}
            for change in (changes if isinstance(changes, list) else [])
            if isinstance(change, dict) and change.get("id")
        ]
    if event.type == "test.run.finished":
        if payload.get("trigger") == "flaky-rerun":
            return []
        tone, text = _run_text(payload)
        return [{**base, "kind": "notice", "tone": tone, "area": "tests", "text": text}]
    if event.type == "checks.finished":
        checkers = payload.get("checkers") if isinstance(payload.get("checkers"), dict) else {}
        assert isinstance(checkers, dict)
        parts = []
        tone = "ok"
        for name, info in sorted(checkers.items()):
            if not isinstance(info, dict):
                continue
            if not info.get("complete"):
                parts.append(f"{name} did not finish ({info.get('error') or 'error'})")
                tone = "warn"
                continue
            new, fixed = len(info.get("new") or []), len(info.get("fixed") or [])
            parts.append(f"{name} {new} new, {fixed} fixed")
            if new:
                tone = "error"
        text = "Checks: " + ("; ".join(parts) if parts else "no checkers")
        return [{**base, "kind": "notice", "tone": tone, "area": "checks", "text": text}]
    if event.type == "checks.baseline":
        names = ", ".join(sorted(payload.get("checkers", {}) or {}))
        text = f"Checks baseline taken for {names}: existing findings are not problems"
        return [{**base, "kind": "notice", "tone": "info", "area": "checks", "text": text}]
    if event.type == "diagnosis.finished":
        status = str(payload.get("status") or "finished").replace("_", " ")
        root = payload.get("root_cause_node")
        text = f"Diagnosis {status}" + (f": {root}" if root else "")
        return [{**base, "kind": "notice", "tone": "info", "area": "diagnosis", "text": text}]
    if event.type == "runtime.error":
        kind = payload.get("exception_type") or "Error"
        message = str(payload.get("message") or "")[:160]
        text = f"Runtime error {kind}: {message}"
        return [{**base, "kind": "notice", "tone": "error", "area": "runtime", "text": text}]
    if event.type == "culprit.isolated":
        proven = payload.get("proven") is True
        text = "Culprit change proven" if proven else "Culprit isolation finished without proof"
        return [{**base, "kind": "notice", "tone": "info", "area": "tests", "text": text}]
    return []


def feed(events: list[Event], limit: int = FEED_LIMIT) -> list[dict[str, Any]]:
    """Map events to feed rows, newest first, at most ``limit`` rows."""
    rows: list[dict[str, Any]] = []
    for event in reversed(events):
        rows.extend(_row(event))
        if len(rows) >= limit:
            break
    return rows[:limit]


def recent(store: Store, after: int = 0, limit: int = FEED_LIMIT) -> list[dict[str, Any]]:
    """Read only the event types the feed shows, newest first, without loading the whole log."""
    marks = ",".join("?" for _ in FEED_TYPES)
    rows = store._db().execute(
        f"SELECT seq, ts, type, payload FROM events WHERE seq > ? AND type IN ({marks}) "
        "ORDER BY seq DESC LIMIT ?",
        (after, *FEED_TYPES, limit * 2),
    )
    events = [
        Event(seq=row[0], ts=row[1], type=row[2], payload=json.loads(row[3]))
        for row in reversed(list(rows))
    ]
    return feed(events, limit)
