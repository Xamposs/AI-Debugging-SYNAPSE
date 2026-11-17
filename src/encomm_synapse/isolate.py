"""Conservative replay of changed hunks in an isolated work copy."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from encomm_synapse.diagnosis.verify import _source_snapshot
from encomm_synapse.diagnosis.work import _safe_path, backup_state, mark_dirty, restore, sync
from encomm_synapse.graph.indexer import Indexer, _discover
from encomm_synapse.live.snapshots import _read_blob, text_blob
from encomm_synapse.llm.config import load_config as load_llm_config
from encomm_synapse.llm.config import redact, secrets
from encomm_synapse.paths import db_path
from encomm_synapse.problems import problems
from encomm_synapse.runner.adapters import TestConfig, detect_adapters, load_config, save_config
from encomm_synapse.runner.run import RunLock, TestRunner
from encomm_synapse.store import Store

Outcome = Literal["fail", "pass", "unresolved"]


@dataclass(frozen=True)
class Hunk:
    path: str
    first: int
    last: int
    replacement: tuple[str, ...]
    after_exists: bool = True


def hunks_for(path: str, before: str | None, after: str | None) -> list[Hunk]:
    """Split a file diff into independently replayable changes."""
    if before == after:
        return []
    if before is None or after is None:
        return [
            Hunk(
                path,
                0,
                len((before or "").splitlines(keepends=True)),
                tuple((after or "").splitlines(keepends=True)),
                after is not None,
            )
        ]
    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
    groups = difflib.SequenceMatcher(None, old, new, autojunk=False).get_grouped_opcodes(3)
    result = []
    for group in groups:
        first, last = group[0][1], group[-1][2]
        replacement = tuple(new[group[0][3] : group[-1][4]])
        result.append(Hunk(path, first, last, replacement))
    return result


def apply_hunks(
    base: dict[str, str | None], hunks: list[Hunk], chosen: set[int]
) -> dict[str, str | None]:
    """Apply non-overlapping groups relative to the same baseline."""
    result = {}
    for path, text in base.items():
        lines = (text or "").splitlines(keepends=True)
        selected = sorted(
            (hunks[i] for i in chosen if hunks[i].path == path), key=lambda h: h.first
        )
        if not selected:
            result[path] = text
            continue
        for hunk in reversed(selected):
            lines[hunk.first : hunk.last] = hunk.replacement
        result[path] = "".join(lines) if selected[-1].after_exists else None
    return result


def ddmin(count: int, run: Callable[[set[int]], Outcome], budget: int = 16) -> dict[str, Any]:
    """Minimize a failing set while reserving runs for independent proof checks."""
    if count < 2 or budget < 3:
        return {"proven": False, "indices": [], "runs": 0, "unresolved": []}
    all_indices = set(range(count))
    current = set(all_indices)
    outcomes: list[dict[str, Any]] = []
    cache: dict[frozenset[int], Outcome] = {}

    def evaluate(indices: set[int], *, fresh: bool = False) -> Outcome:
        key = frozenset(indices)
        if not fresh and key in cache:
            return cache[key]
        outcome = run(indices)
        outcomes.append({"indices": sorted(indices), "outcome": outcome})
        cache[key] = outcome
        return outcome

    if evaluate(current) != "fail":
        return {
            "proven": False,
            "indices": sorted(current),
            "runs": len(outcomes),
            "unresolved": [o for o in outcomes if o["outcome"] == "unresolved"],
        }
    granularity = 2
    complete = True
    while len(current) >= 2:
        ordered = sorted(current)
        chunks = [set(ordered[i::granularity]) for i in range(granularity)]
        chunks = [chunk for chunk in chunks if chunk]
        reduced = False
        for trial in [*chunks, *(current - chunk for chunk in chunks)]:
            if (
                trial
                and trial != current
                and frozenset(trial) not in cache
                and len(outcomes) >= budget - 2
            ):
                complete = False
                break
            if trial and trial != current and evaluate(trial) == "fail":
                current = trial
                granularity = max(2, granularity - 1)
                reduced = True
                break
        if not complete:
            break
        if reduced:
            continue
        if granularity >= len(current):
            break
        granularity = min(len(current), granularity * 2)
    repeat = evaluate(current, fresh=True) if len(outcomes) < budget else "unresolved"
    complement = (
        evaluate(all_indices - current, fresh=True) if len(outcomes) < budget else "unresolved"
    )
    unresolved = [outcome for outcome in outcomes if outcome["outcome"] == "unresolved"]
    return {
        "proven": bool(complete and repeat == "fail" and complement == "pass" and not unresolved),
        "indices": sorted(current),
        "runs": len(outcomes),
        "unresolved": unresolved,
    }


def _signature(message: str, text: str) -> tuple[str, str]:
    combined = message + "\n" + text
    matches = re.findall(
        r"^\s*(?:E\s+)?([A-Za-z_][\w.]*(?:Error|Exception))(?=\s*:|\s*$)",
        combined,
        flags=re.MULTILINE,
    )
    if matches:
        return "exception", matches[-1]
    return "assertion", " ".join(message.split())[:80]


def _history(
    state: Path, problem: dict[str, Any]
) -> tuple[int, int, list[str], dict[str, tuple[str, str]]]:
    tests = [str(item["test_id"]) for item in problem["tests"]]
    introduced = {str(item.get("introduced_in")) for item in problem["tests"]}
    if not tests or len(introduced) != 1 or "None" in introduced:
        raise ValueError("regression has no common introduction run")
    with Store(db_path(state)) as store:
        history = [
            row for row in store.test_history() if not row["rerun"] and row["test_id"] in tests
        ]
    failures = [
        row
        for row in history
        if row["run_id"] in introduced and row["status"] in {"failed", "error"}
    ]
    if not failures:
        raise ValueError("introduction results unavailable")
    red = max(int(row["seq"]) for row in failures)
    by_run: dict[str, dict[str, dict[str, Any]]] = {}
    for row in history:
        if int(row["seq"]) < red:
            by_run.setdefault(str(row["run_id"]), {})[str(row["test_id"])] = row
    green_runs = [
        rows
        for rows in by_run.values()
        if all(test in rows and rows[test]["status"] == "passed" for test in tests)
    ]
    if not green_runs:
        raise ValueError("no common last-green run")
    green = max(max(int(row["seq"]) for row in rows.values()) for rows in green_runs)
    signatures: dict[str, tuple[str, str]] = {}
    for row in failures:
        detail = json.loads(row["detail"] or "{}")
        sig = _signature(str(detail.get("message") or ""), str(detail.get("text") or ""))
        if sig[1]:
            signatures[str(row["test_id"])] = sig
    if not signatures:
        raise ValueError("original failure signature unavailable")
    return green, red, tests, signatures


def _versions(state: Path, green: int, red: int) -> tuple[dict[str, str | None], list[Hunk]]:
    with Store(db_path(state)) as store:
        events = store.events_since(green)
        versions = store.file_versions()
    paths = {
        str(change["path"])
        for event in events
        if event.seq <= red and event.type == "node.changed"
        for change in event.payload.get("changes", [])
        if isinstance(change, dict) and isinstance(change.get("path"), str)
    }
    before: dict[str, str | None] = {}
    all_hunks: list[Hunk] = []
    for path in sorted(paths):
        rows = [(seq, sha) for seq, name, sha in versions if name == path]
        old_rows = [sha for seq, sha in rows if seq <= green]
        new_rows = [sha for seq, sha in rows if seq <= red]
        additions = [
            change
            for event in events
            if event.seq <= red and event.type == "node.changed"
            for change in event.payload.get("changes", [])
            if isinstance(change, dict) and change.get("path") == path
        ]
        if not new_rows or (
            not old_rows
            and not any(
                item.get("change") == "added" and item.get("kind") == "file" for item in additions
            )
        ):
            raise ValueError("a changed file snapshot is unavailable")
        old_sha = old_rows[-1] if old_rows else None
        new_sha = new_rows[-1]
        old = _read_blob(state, old_sha) if old_sha else None
        new = _read_blob(state, new_sha) if new_sha else None
        if (old_sha is not None and old is None) or (new_sha is not None and new is None):
            raise ValueError("a changed file snapshot is unavailable")
        before[path] = old
        all_hunks.extend(hunks_for(path, old, new))
    if len(all_hunks) < 2:
        raise ValueError("fewer than two replayable hunks")
    return before, all_hunks


def isolate(
    root: Path,
    state: Path,
    problem_id: str,
    *,
    budget: int | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Replay a current regression in a work copy, never in the observed repository."""
    root, state = root.resolve(), state.resolve()
    if not root.is_dir() or state == root or state.is_relative_to(root):
        raise ValueError("work state must be outside the target")
    if budget is None:
        try:
            configured = json.loads((state / "isolate.json").read_text(encoding="utf-8"))
            value = configured.get("max_runs", 16)
            budget = value if isinstance(value, int) and not isinstance(value, bool) else 16
        except (OSError, ValueError, AttributeError):
            budget = 16
    if not 3 <= budget <= 16:
        raise ValueError("isolation budget must be between 3 and 16")
    matching = [item for item in problems(state, root) if item["id"] == problem_id]
    if not matching or matching[0]["kind"] != "regression":
        raise ValueError("unknown regression problem")
    problem = matching[0]
    green, red, tests, expected = _history(state, problem)
    base, hunks = _versions(state, green, red)
    with Store(db_path(state)) as store:
        if any(event.type == "node.changed" for event in store.events_since(red)):
            raise ValueError("target changed after the regression was introduced")
    with Store(db_path(state)) as store:
        versions = store.file_versions()
    at_red: dict[str, str | None] = {}
    for seq, name, digest in versions:
        if seq <= red:
            at_red[name] = digest
    candidates = _discover(root, state)
    observed = _source_snapshot(root, sorted(set(at_red) | set(candidates)))
    for name, content in observed.items():
        if name not in at_red:
            if content is not None and text_blob(content):
                raise ValueError("target has an unsnapshotted text file")
            continue
        digest = at_red[name]
        if (content is None and digest is not None) or (
            content is not None
            and (digest is None or hashlib.sha256(content).hexdigest() != digest)
        ):
            raise ValueError("target no longer matches the failing snapshot")
    config = load_config(state)
    adapters = detect_adapters(root, config)
    if config.command is not None or not any(
        item.name == "pytest" and item.available for item in adapters
    ):
        raise ValueError("exact selected test replay is unavailable")
    if any(not test.partition("::")[0].endswith(".py") for test in tests):
        raise ValueError("exact selected test replay is unavailable")
    llm = load_llm_config(config_dir)
    hidden = tuple(secrets(llm))
    if any(
        secret and text is not None and secret in text
        for secret in hidden
        for text in base.values()
    ):
        raise ValueError("snapshots contain configured credentials")
    work, meta = state / "work" / "isolate", state / "work" / "isolate-state"
    work_state = meta / "runs" / uuid.uuid4().hex
    for target in (work, meta, work_state):
        if target.is_symlink() or not target.resolve().is_relative_to(state):
            raise ValueError("unsafe isolation work directory")
    state.mkdir(parents=True, exist_ok=True)
    lock = RunLock(state, "isolate-" + uuid.uuid4().hex, config.timeout_s)
    lock.acquire()
    deadline = time.monotonic() + config.timeout_s
    try:
        work.mkdir(parents=True, exist_ok=True)
        meta.mkdir(parents=True, exist_ok=True)
        restore(root, work, meta, hidden)
        sync(root, work, meta, hidden)
        backup_state(state, work_state)
        save_config(work_state, TestConfig(timeout_s=config.timeout_s, rerun_failed=0))
        paths = sorted(base)
        mark_dirty(meta, paths)

        def trial(chosen: set[int]) -> Outcome:
            if time.monotonic() >= deadline:
                return "unresolved"
            restore(root, work, meta, hidden)
            sync(root, work, meta, hidden)
            mark_dirty(meta, paths)
            contents = apply_hunks(base, hunks, chosen)
            for name, text in contents.items():
                destination = _safe_path(work, name)
                if text is None:
                    destination.unlink(missing_ok=True)
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(text.encode("utf-8"))
            Indexer(work, work_state).index_files(paths)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "unresolved"
            save_config(work_state, TestConfig(timeout_s=remaining, rerun_failed=0))
            summary = TestRunner(
                work,
                work_state,
                adapter_names=["pytest"],
                extra_pythonpath=[work, work / "src"],
                excluded_env_values=hidden,
            ).run(trigger="isolate", selection=tests)
            if (
                summary.error
                or summary.totals.get("skipped", 0)
                or not summary.totals.get("tests", 0)
            ):
                return "unresolved"
            if _source_snapshot(work, list(contents)) != {
                name: text.encode("utf-8") if text is not None else None
                for name, text in contents.items()
            }:
                return "unresolved"
            with Store(db_path(work_state)) as store:
                statuses = store.test_statuses_for_run(summary.run_id)
                details = store.test_details()
            if any(statuses.get(test) not in {"passed", "failed", "error"} for test in tests):
                return "unresolved"
            if not summary.failures:
                return (
                    "pass"
                    if all(statuses.get(test) == "passed" for test in tests)
                    else "unresolved"
                )
            matched = False
            for failure in summary.failures:
                test_id = str(failure.get("test_id"))
                if test_id not in expected or failure.get("status") != "failed":
                    return "unresolved"
                detail = json.loads(details.get(test_id, "{}"))
                signature = _signature(
                    str(detail.get("message") or ""), str(detail.get("text") or "")
                )
                if signature != expected[test_id]:
                    return "unresolved"
                matched = True
            return "fail" if matched else "unresolved"

        result = ddmin(len(hunks), trial, budget)
        if _source_snapshot(root, sorted(set(at_red) | set(_discover(root, state)))) != observed:
            result["proven"] = False
            result["unresolved"].append({"reason": "target changed during isolation"})
        with Store(db_path(state)) as store:
            if any(event.type == "node.changed" for event in store.events_since(red)):
                result["proven"] = False
                result["unresolved"].append({"reason": "new changes during isolation"})
        chosen = set(result.pop("indices"))
        after = apply_hunks(base, hunks, chosen)
        diff = "".join(
            "".join(
                difflib.unified_diff(
                    (base[path] or "").splitlines(keepends=True),
                    (after[path] or "").splitlines(keepends=True),
                    fromfile="a/" + path if base[path] is not None else "/dev/null",
                    tofile="b/" + path if after[path] is not None else "/dev/null",
                )
            )
            for path in sorted(base)
        )
        result.update(
            {
                "problem_id": problem_id,
                "introduced_in": problem["tests"][0]["introduced_in"],
                "hunks": [
                    {
                        "path": redact(hunks[i].path, list(hidden)),
                        "start": hunks[i].first + 1,
                        "end": hunks[i].last,
                    }
                    for i in sorted(chosen)
                ],
                "diff": redact(diff, list(hidden)),
            }
        )
        with Store(db_path(state)) as store:
            store.append_event("culprit.isolated", result)
        return result
    finally:
        try:
            if work.is_dir() and meta.is_dir():
                restore(root, work, meta, hidden)
                sync(root, work, meta, hidden)
        finally:
            lock.release()


def latest_isolation(state: Path, problem: dict[str, Any]) -> dict[str, Any] | None:
    """Return proof only while the observed code and failure remain the same."""
    tests = problem.get("tests") or []
    if not tests:
        return None
    introduced = tests[0].get("introduced_in")
    with Store(db_path(state)) as store:
        events = store.events_since(0)
        details = store.test_details()
    candidate = next(
        (
            event
            for event in reversed(events)
            if event.type == "culprit.isolated"
            and event.payload.get("problem_id") == problem["id"]
            and event.payload.get("introduced_in") == introduced
        ),
        None,
    )
    if candidate is None or candidate.payload.get("proven") is not True:
        return None
    if any(event.type == "node.changed" for event in events if event.seq > candidate.seq):
        return None
    try:
        _, _, _, expected = _history(state, problem)
        for failure in tests:
            test_id = str(failure["test_id"])
            detail = json.loads(details.get(test_id, "{}"))
            signature = _signature(str(detail.get("message") or ""), str(detail.get("text") or ""))
            if test_id not in expected or signature != expected[test_id]:
                return None
    except (KeyError, TypeError, ValueError):
        return None
    return candidate.payload
