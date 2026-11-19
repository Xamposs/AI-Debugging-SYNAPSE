"""Execute detected adapters, collect their reports and merge one test run."""

from __future__ import annotations

import os
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, Any

from encomm_synapse import proc
from encomm_synapse.analysis import current_test_state, suspects
from encomm_synapse.paths import db_path
from encomm_synapse.runner.adapters import Adapter, TestConfig, format_limit, run_limit
from encomm_synapse.runner.formats import parse_go_json, parse_libtest, parse_trx
from encomm_synapse.runner.junit import CaseResult, parse_junit
from encomm_synapse.runner.progress import RunProgress
from encomm_synapse.runner.selection import selection_args
from encomm_synapse.runner.shadow import sync_shadow
from encomm_synapse.store import Store

if TYPE_CHECKING:
    from encomm_synapse.runner.run import RunSummary, TestRunner


def _collect(
    adapter: Adapter, junit: Path, trx: Path, working: Path, output: str
) -> list[CaseResult]:
    if adapter.report == "go_json":
        return parse_go_json(output)
    if adapter.report == "libtest":
        return parse_libtest(output)
    if adapter.report == "trx":
        return parse_trx(trx)
    paths = sorted(working.glob(adapter.report_glob)) if adapter.report_glob else [junit]
    if not paths or not all(path.is_file() for path in paths):
        raise FileNotFoundError("the test run produced no JUnit report")
    return [case for path in paths for case in parse_junit(path)]


def _with_selection(command: list[str], adapter: str, arguments: list[str]) -> list[str]:
    if adapter == "go" and arguments:
        return [*command[:-1], *arguments]
    return [*command, *arguments]


def run_adapters(
    runner: TestRunner,
    run_id: str,
    trigger: str,
    selection: list[str] | None,
    config: TestConfig,
    adapters: list[Adapter],
) -> RunSummary:
    """Run every adapter in order under one run ID and append merged result events."""
    from encomm_synapse.runner.run import (
        RunSummary,
        _ingest,
        _install_plugin,
        _install_progress_plugin,
        _kill_tree,
        _prune,
        _supports_tracing,
        _totals,
        failure_path,
        resolve_test_id,
    )

    started = time.perf_counter()
    state = runner.state_dir.resolve()
    state.mkdir(parents=True, exist_ok=True)
    if state == runner.root or state.is_relative_to(runner.root):
        raise ValueError("test state directory must be outside the target")
    log = state / f"test-{run_id}.log"
    all_cases: list[CaseResult] = []
    failures: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    exit_codes: list[int] = []
    traced = False
    stopped = False
    limit = run_limit(config, trigger)
    shadow: Path | None = None
    known_tests = current_test_state(state).known_tests
    runner._append(
        "test.run.started",
        {
            "run_id": run_id,
            "trigger": trigger,
            "adapter": adapters[0].name,
            "adapters": [item.name for item in adapters],
            "selection": selection,
        },
    )
    with Store(db_path(state)) as store:
        nodes = store.nodes()
    file_paths = {node.path for node in nodes if node.kind == "file"}
    node_ids = {node.id for node in nodes}
    nodes_by_path: dict[str, list[Any]] = {}
    for node in nodes:
        nodes_by_path.setdefault(node.path, []).append(node)

    with log.open("wb") as log_file:
        for adapter in adapters:
            timed_out = False
            if runner._cancelled.is_set():
                errors[adapter.name] = "cancelled"
                break
            if stopped:
                errors[adapter.name] = "not started: the time limit was reached"
                continue
            if not adapter.available:
                errors[adapter.name] = f"{adapter.missing_tool or adapter.name} not found"
                continue
            choices = selection_args(adapter.name, selection or [])
            full_run = bool(selection) and all(not choice for choice in choices)
            if trigger == "auto" and full_run and known_tests > 300:
                runner._append(
                    "test.selection.skipped",
                    {
                        "adapter": adapter.name,
                        "count": known_tests,
                        "reason": "too many tests; run manually",
                    },
                )
                continue
            if full_run and trigger in {"auto", "affected", "failed"}:
                runner._append(
                    "test.selection.skipped",
                    {
                        "adapter": adapter.name,
                        "count": len(selection or []),
                        "reason": "the adapter cannot select these tests",
                    },
                )
                continue
            if adapter.mode == "shadow" and shadow is None:
                try:
                    shadow = sync_shadow(runner.root, state)
                except OSError as exc:
                    errors[adapter.name] = f"could not prepare shadow: {exc}"
                    continue
            working = shadow if adapter.mode == "shadow" and shadow is not None else runner.root
            if adapter.report_glob:
                for old_report in working.glob(adapter.report_glob):
                    if old_report.is_file():
                        old_report.unlink()
            for index, args in enumerate(choices):
                junit = state / f"junit-{run_id}-{adapter.name}-{index}.xml"
                trx_name = f"result-{run_id}-{adapter.name}-{index}.trx"
                trx_path = state / "trx" / trx_name
                trace = state / f"trace-{run_id}-{adapter.name}-{index}.json"
                trx_path.parent.mkdir(parents=True, exist_ok=True)
                steps = adapter.resolved_steps(
                    junit, runner.root, state, shadow or state / "shadow", Path(trx_name)
                )
                steps[-1] = _with_selection(steps[-1], adapter.name, args)
                _, extra_env = adapter.resolve(
                    junit, runner.root, state, shadow or state / "shadow", Path(trx_name)
                )
                env = runner.process_environment()
                env.update(extra_env)
                env["PYTHONDONTWRITEBYTECODE"] = "1"
                temporary = state / f"t-{run_id}-{index}"
                temporary.mkdir(parents=True, exist_ok=True)
                env.update(
                    {"TEMP": str(temporary), "TMP": str(temporary), "TMPDIR": str(temporary)}
                )
                progress: RunProgress | None = None
                if adapter.name == "pytest":
                    plugin = _install_progress_plugin(state)
                    command = steps[-1]
                    command.insert(command.index("pytest") + 1, "-p")
                    command.insert(command.index("pytest") + 2, "synapse_progress")
                    if _supports_tracing(adapter.python, state):
                        _install_plugin(state)
                        command.insert(command.index("pytest") + 1, "-p")
                        command.insert(command.index("pytest") + 2, "synapse_trace")
                        env["SYNAPSE_TRACE_OUT"] = str(trace)
                        traced = True
                    command.append(f"--basetemp={temporary / 'p'}")
                    env["PYTHONPATH"] = os.pathsep.join(
                        [str(plugin), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])]
                    )
                    progress_path = state / f"progress-{run_id}-{index}.jsonl"
                    progress_path.unlink(missing_ok=True)
                    env["SYNAPSE_PROGRESS_OUT"] = str(progress_path)
                    progress = RunProgress(
                        progress_path,
                        run_id,
                        lambda payload: runner._append("test.progress", payload),
                    )
                    runner._progress = progress
                    progress.start()
                if runner.extra_pythonpath:
                    env["PYTHONPATH"] = os.pathsep.join(
                        [
                            *(str(path) for path in runner.extra_pythonpath),
                            *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []),
                        ]
                    )
                output = b""
                failed_step = False
                for step_index, command in enumerate(steps):
                    if runner._cancelled.is_set():
                        errors[adapter.name] = "cancelled"
                        failed_step = True
                        break
                    try:
                        process = proc.popen(
                            command,
                            long_job=True,
                            cwd=working,
                            env=env,
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            start_new_session=os.name != "nt",
                        )
                        runner.track_process(process)
                        try:
                            output, _ = process.communicate(timeout=limit)
                        except subprocess.TimeoutExpired:
                            _kill_tree(process)
                            output, _ = process.communicate()
                            assert limit is not None
                            errors[adapter.name] = (
                                f"stopped after {format_limit(limit)} (time limit)"
                            )
                            log_file.write(f"\n[{adapter.name} step {step_index + 1}]\n".encode())
                            log_file.write(output)
                            log_file.write(b"\n[stopped: time limit]\n")
                            log_file.flush()
                            failed_step = True
                            timed_out = step_index == len(steps) - 1
                            stopped = True
                            break
                        finally:
                            runner.clear_process(process)
                        if runner._cancelled.is_set():
                            errors[adapter.name] = "cancelled"
                            failed_step = True
                            break
                    except OSError as exc:
                        errors[adapter.name] = f"could not start {adapter.name}: {exc}"
                        failed_step = True
                        break
                    log_file.write(f"\n[{adapter.name} step {step_index + 1}]\n".encode())
                    log_file.write(output)
                    log_file.flush()
                    exit_codes.append(process.returncode)
                    if step_index < len(steps) - 1 and process.returncode != 0:
                        tail = output.decode("utf-8", "replace")[-2000:]
                        errors[adapter.name] = f"{adapter.name} build step failed: {tail}"
                        failed_step = True
                        break
                completed = progress.finish() if progress is not None else []
                if failed_step and not runner._cancelled.is_set() and not timed_out:
                    continue
                if runner._cancelled.is_set():
                    cases = completed
                elif timed_out:
                    try:
                        cases = _collect(
                            adapter, junit, trx_path, working, output.decode("utf-8", "replace")
                        )
                    except (OSError, ET.ParseError, ValueError):
                        cases = []
                    cases = cases or completed
                else:
                    try:
                        cases = _collect(
                            adapter, junit, trx_path, working, output.decode("utf-8", "replace")
                        )
                    except (OSError, ET.ParseError, ValueError) as exc:
                        errors[adapter.name] = str(exc)
                        continue
                if (
                    not runner._cancelled.is_set()
                    and not timed_out
                    and process.returncode != 0
                    and not cases
                ):
                    tail = output.decode("utf-8", "replace")[-2000:]
                    errors[adapter.name] = f"{adapter.name} failed without test results: {tail}"
                    continue
                all_cases.extend(cases)
                details: dict[str, str] = {}
                for case in cases:
                    if case.status not in {"failed", "error"}:
                        continue
                    test_id, own = resolve_test_id(case.classname, case.name, file_paths, node_ids)
                    frames, path = failure_path(working, case.text, own, nodes_by_path)
                    payload: dict[str, Any] = {
                        "run_id": run_id,
                        "test_id": test_id,
                        "classname": case.classname,
                        "name": case.name,
                        "status": case.status,
                        "message": case.message,
                        "frames": frames,
                        "failure_path": path,
                    }
                    failures.append(payload)
                    import json

                    details[test_id] = json.dumps({**payload, "text": case.text})
                    runner._append("test.result", payload)
                _ingest(working, state, trace, cases, run_id, details)
    totals = _totals(all_cases)
    error = "; ".join(f"{name}: {message}" for name, message in errors.items()) or None
    duration = int((time.perf_counter() - started) * 1000)
    exit_code = next(
        (code for code in exit_codes if code != 0), exit_codes[-1] if exit_codes else None
    )
    summary = RunSummary(
        run_id, adapters[0].name, exit_code, duration, totals, failures, error, traced, selection
    )
    runner._append(
        "test.run.finished",
        {
            "run_id": run_id,
            "trigger": trigger,
            "adapter": adapters[0].name,
            "adapters": [item.name for item in adapters],
            "adapter_errors": errors,
            "exit_code": exit_code,
            "duration_ms": duration,
            "totals": totals,
            "error": error,
            "cancelled": runner._cancelled.is_set(),
            "stopped": "time_limit" if stopped else None,
            "limit_s": limit,
            "selection": selection,
        },
    )
    runner._append(
        "suspicion.updated",
        {
            "suspects": [
                {
                    "node_id": item.node_id,
                    "score": item.score,
                    "proximity": item.proximity,
                    "failed": item.failed,
                    "passed": item.passed,
                }
                for item in suspects(state)
            ]
        },
    )
    _prune(state)
    return summary
