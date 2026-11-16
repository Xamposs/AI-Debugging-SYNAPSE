"""Seed Python mutations in a disposable copy and measure localization ranks."""

from __future__ import annotations

import ast
import copy
import json
import random
import shutil
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast

from encomm_synapse.analysis import (
    combined_key,
    current_test_state,
    failure_proximities,
    is_test_node,
    suspects,
)
from encomm_synapse.graph.indexer import SKIP_DIRS, Indexer
from encomm_synapse.llm.config import LlmConfig, redact, secrets
from encomm_synapse.llm.config import load_config as load_llm_config
from encomm_synapse.model import Node
from encomm_synapse.paths import db_path
from encomm_synapse.runner.junit import parse_junit
from encomm_synapse.runner.run import TestRunner, resolve_test_id
from encomm_synapse.store import Store

Status = Literal["detected", "survived", "uncovered", "error"]


@dataclass(frozen=True)
class Site:
    id: str
    path: str
    node_id: str
    line: int
    col_offset: int
    end_col_offset: int
    operator: str
    original: str
    mutated: str


@dataclass(frozen=True)
class MutantResult:
    id: str
    path: str
    node_id: str
    line: int
    operator: str
    original: str
    mutated: str
    status: Status
    ochiai_rank: int | None
    combined_rank: int | None
    path_hit: bool
    tests_run: list[str]
    duration_ms: int
    error: str | None = None


@dataclass(frozen=True)
class BenchReport:
    bench_id: str
    report_dir: Path
    baseline_totals: dict[str, int]
    mutants: list[MutantResult]
    summary: dict[str, int]
    include_uncovered: bool = False
    uncovered_dropped: int = 0
    diagnosis: dict[str, Any] | None = None


OPPOSITES: dict[type[ast.AST], type[ast.AST]] = {
    ast.Lt: ast.GtE,
    ast.GtE: ast.Lt,
    ast.LtE: ast.Gt,
    ast.Gt: ast.LtE,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.And: ast.Or,
    ast.Or: ast.And,
}


def _mutation(node: ast.AST) -> tuple[str, ast.AST] | None:
    changed = copy.deepcopy(node)
    if isinstance(changed, ast.Compare) and len(changed.ops) == 1:
        operator = OPPOSITES.get(type(changed.ops[0]))
        if operator is not None:
            changed.ops[0] = cast(ast.cmpop, operator())
            return "compare", changed
    if isinstance(changed, ast.BinOp):
        operator = OPPOSITES.get(type(changed.op))
        if operator is not None:
            changed.op = cast(ast.operator, operator())
            return "arithmetic", changed
    if isinstance(changed, ast.BoolOp):
        operator = OPPOSITES.get(type(changed.op))
        if operator is not None:
            changed.op = cast(ast.boolop, operator())
            return "boolean", changed
    if isinstance(changed, ast.Constant) and type(changed.value) is int:
        changed.value += 1
        return "constant", changed
    return None


def _test_path(path: str) -> bool:
    pure = PurePosixPath(path)
    return (
        any(part in {"test", "tests"} for part in pure.parts[:-1])
        or pure.name.startswith("test_")
        or pure.name.endswith("_test.py")
    )


def _sites(root: Path, nodes: list[Node], scope: str | None) -> list[Site]:
    by_path: dict[str, list[Node]] = defaultdict(list)
    for graph_node in nodes:
        if (
            graph_node.kind in {"function", "method"}
            and graph_node.path.endswith(".py")
            and not _test_path(graph_node.path)
            and (scope is None or graph_node.path.startswith(scope))
        ):
            by_path[graph_node.path].append(graph_node)
    result: list[Site] = []
    for path, functions in sorted(by_path.items()):
        source = (root / path).read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=path)
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Compare, ast.BinOp, ast.BoolOp, ast.Constant)):
                continue
            if node.lineno != node.end_lineno:
                continue
            mutation = _mutation(node)
            if mutation is None:
                continue
            operator, changed = mutation
            line = node.lineno
            matching = [item for item in functions if item.start_line <= line <= item.end_line]
            if not matching or node.end_col_offset is None:
                continue
            owner = max(matching, key=lambda item: (item.start_line, -item.end_line))
            original = ast.get_source_segment(source, node)
            if original is None:
                continue
            result.append(
                Site(
                    id=f"{path}:{line}:{node.col_offset}:{operator}",
                    path=path,
                    node_id=owner.id,
                    line=line,
                    col_offset=node.col_offset,
                    end_col_offset=node.end_col_offset,
                    operator=operator,
                    original=original,
                    mutated=ast.unparse(changed),
                )
            )
    return sorted(result, key=lambda site: (site.path, site.line, site.col_offset, site.operator))


def _ranks(
    state: Path, node_id: str, failures: list[dict[str, Any]]
) -> tuple[int | None, int | None, bool]:
    scores = {item.node_id: item.score for item in suspects(state, limit=10**9)}
    proximity = failure_proximities(current_test_state(state).failures)
    with Store(db_path(state)) as store:
        candidates = {
            node.id for node in store.nodes() if node.kind != "file" and not is_test_node(node)
        }
    score = scores.get(node_id, 0.0)
    ochiai = (
        1 + sum(value >= score for key, value in scores.items() if key != node_id)
        if score
        else None
    )
    key = combined_key(score, proximity.get(node_id, 0.0))
    combined = (
        1
        + sum(
            combined_key(scores.get(item, 0.0), proximity.get(item, 0.0)) >= key
            for item in candidates
            if item != node_id
        )
        if key != (0.0, 0.0) and node_id in candidates
        else None
    )
    return ochiai, combined, node_id in failure_proximities(failures)


def _summary(mutants: list[MutantResult]) -> dict[str, int]:
    detected = [item for item in mutants if item.status == "detected"]
    summary = {
        "mutants": len(mutants),
        "detected": len(detected),
        "survived": sum(item.status == "survived" for item in mutants),
        "uncovered": sum(item.status == "uncovered" for item in mutants),
        "errors": sum(item.status == "error" for item in mutants),
    }
    for kind in ("ochiai", "combined"):
        for limit in (1, 3, 5):
            summary[f"{kind}_top{limit}"] = sum(
                rank is not None and rank <= limit
                for item in detected
                for rank in [item.ochiai_rank if kind == "ochiai" else item.combined_rank]
            )
    return summary


def _percent(value: int, total: int) -> str:
    return f"{100 * value / total:.1f}%" if total else "n/a"


def summary_lines(summary: dict[str, int]) -> list[str]:
    """Format all counts and localization percentages over detected mutants."""
    detected = summary["detected"]
    lines = []
    for key, value in summary.items():
        if key.startswith(("ochiai_", "combined_")):
            lines.append(f"{key}: {value} ({_percent(value, detected)} of detected)")
        elif key != "mutants":
            lines.append(f"{key}: {value} ({_percent(value, summary['mutants'])} of mutants)")
        else:
            lines.append(f"{key}: {value}")
    return lines


def _write_reports(report: BenchReport) -> None:
    payload = {
        "bench_id": report.bench_id,
        "baseline_totals": report.baseline_totals,
        "summary": report.summary,
        "include_uncovered": report.include_uncovered,
        "uncovered_dropped": report.uncovered_dropped,
        "mutants": [asdict(item) for item in report.mutants],
        "diagnosis": report.diagnosis,
    }
    (report.report_dir / "report.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    mode = "including uncovered" if report.include_uncovered else "covered only"
    rows = [
        "# Mutation benchmark",
        "",
        f"Sampling mode: {mode}",
        f"Uncovered sites dropped: {report.uncovered_dropped}",
        "",
        "## Summary",
        "",
    ]
    rows.extend(f"- {line}" for line in summary_lines(report.summary))
    rows.extend(
        [
            "",
            "## Mutants",
            "",
            "| ID | Original | Mutated | Status | Ochiai | Combined | Path hit | Tests | Error |",
            "| --- | --- | --- | --- | ---: | ---: | --- | --- | --- |",
        ]
    )
    for item in report.mutants:

        def cell(value: object) -> str:
            return str(value).replace("|", "\\|").replace("\n", " ")

        rows.append(
            "| "
            + " | ".join(
                cell(value)
                for value in (
                    item.id,
                    item.original,
                    item.mutated,
                    item.status,
                    item.ochiai_rank if item.ochiai_rank is not None else "—",
                    item.combined_rank if item.combined_rank is not None else "—",
                    item.path_hit,
                    ", ".join(item.tests_run),
                    item.error or "",
                )
            )
            + " |"
        )
    if report.diagnosis is not None:
        rows.extend(["", "## Diagnosis", ""])
        for mode, summary in report.diagnosis["modes"].items():
            rows.extend([f"### {mode}", ""])
            rows.extend(f"- {key}: {value}" for key, value in summary.items())
            rows.append("")
        comparison = report.diagnosis["comparison"]
        if comparison:
            rows.append("### Comparison")
            rows.append("")
            modes = list(report.diagnosis["modes"])
            rows.append("| Mutant | " + " | ".join(modes) + " |")
            rows.append("| --- | " + " | ".join("---" for _ in modes) + " |")
            for mutant, values in comparison.get("per_mutant", {}).items():
                cells = [
                    f"{values[mode]['status']} ({values[mode]['verdict']})"
                    if mode in values
                    else "—"
                    for mode in modes
                ]
                rows.append("| " + mutant + " | " + " | ".join(cells) + " |")
            rows.append("")
        rows.extend(["### Diagnosis per mutant", ""])
        for record in report.diagnosis["mutants"]:
            description = json.dumps(record, ensure_ascii=False)
            rows.append(f"- {record['mutant_id']} ({record['mode']}): {description}")
    (report.report_dir / "report.md").write_text(
        "\n".join(rows) + "\n", encoding="utf-8", newline="\n"
    )


def _ignore(directory: str, names: list[str]) -> set[str]:
    base = Path(directory)
    return {name for name in names if name in SKIP_DIRS or (base / name).is_symlink()}


def run_benchmark(
    root: Path,
    state_dir: Path,
    *,
    max_mutants: int | None = None,
    seed: int = 0,
    scope: str | None = None,
    test_paths: Sequence[str] = (),
    include_uncovered: bool = False,
    diagnose: bool = False,
    diagnose_mode: Literal[
        "consensus", "single", "pair", "pair_arbiter", "panel", "compare"
    ] = "consensus",
    yes: bool = False,
    llm_config: LlmConfig | None = None,
    before_diagnosis: Callable[[dict[str, Any]], None] | None = None,
) -> BenchReport:
    """Benchmark mutations in a temporary project copy; never alter the observed target."""
    root = root.resolve()
    state_dir = state_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    if state_dir == root or state_dir.is_relative_to(root):
        raise ValueError("benchmark state directory must be outside the target")
    if max_mutants is not None and max_mutants < 0:
        raise ValueError("max_mutants must be non-negative")
    config: LlmConfig | None = None
    modes: list[str] = []
    diagnosis_records: list[dict[str, Any]] = []
    if diagnose:
        from encomm_synapse.bench_diagnosis import expected_calls
        from encomm_synapse.llm.config import mode_options, select_mode

        if max_mutants is None:
            raise ValueError("--max-mutants is required for diagnosis benchmarks")
        config = llm_config or load_llm_config()
        if not config.roles.a:
            raise ValueError("roles.a must name a configured provider")
        if diagnose_mode not in {"consensus", "single", "pair", "pair_arbiter", "panel", "compare"}:
            raise ValueError("invalid diagnosis mode")
        if diagnose_mode == "compare":
            modes = [name for name, info in mode_options(config).items() if info["available"]]
        else:
            select_mode(config, None if diagnose_mode == "consensus" else diagnose_mode)
            modes = [diagnose_mode]
        calls = expected_calls(config, diagnose_mode, max_mutants)
        print(f"Maximum model calls: {calls}", flush=True)
        if calls > 20 and not yes:
            raise ValueError("more than 20 model calls are possible; pass --yes")
    for test_path in test_paths:
        path = PurePosixPath(test_path.replace("\\", "/").split("::", 1)[0])
        if path.is_absolute() or ".." in path.parts or ":" in str(path):
            raise ValueError(f"test path must be relative to the copy: {test_path}")
    bench_id = uuid.uuid4().hex[:16]
    report_dir = state_dir / "bench" / bench_id
    copied, state = report_dir / "repo", report_dir / "state"
    report_dir.mkdir(parents=True)
    try:
        hidden = secrets(config) if config is not None else []
        needles = [value.encode("utf-8") for value in hidden]

        def copy_without_secrets(source: str, destination: str) -> str:
            data = Path(source).read_bytes()
            if any(needle in data or needle in source.encode("utf-8") for needle in needles):
                raise ValueError("target contains configured credentials")
            Path(destination).write_bytes(data)
            shutil.copystat(source, destination)
            return destination

        if needles:
            shutil.copytree(root, copied, ignore=_ignore, copy_function=copy_without_secrets)
        else:
            shutil.copytree(root, copied, ignore=_ignore)
        extra = [copied]
        if (copied / "src").is_dir():
            extra.append(copied / "src")
        Indexer(copied, state).index()
        with Store(db_path(state)) as store:
            if not any(node.lang == "python" for node in store.nodes()):
                raise ValueError("benchmark supports Python projects only")
        runner = TestRunner(
            copied,
            state,
            extra_pythonpath=extra,
            adapter_names=("pytest",),
            excluded_env_values=tuple(hidden),
        )
        baseline = runner.run(trigger="bench-baseline", selection=list(test_paths) or None)
        if baseline.error:
            raise RuntimeError(f"baseline run failed: {baseline.error}")
        with Store(db_path(state)) as store:
            statuses, coverage = store.benchmark_snapshot()
            nodes = store.nodes()
        if not baseline.traced or not coverage:
            raise RuntimeError(
                "baseline produced no coverage rows; tests did not execute the copied sources"
            )
        passing = {test_id for test_id, status, *_ in statuses if status == "passed"}
        # The runner aggregates parameter cases under a graph test id. Exclude that
        # whole id when any case failed, so a passing sibling cannot re-run it.
        file_paths = {node.path for node in nodes if node.kind == "file"}
        node_ids = {node.id for node in nodes}
        for case in parse_junit(state / f"junit-{baseline.run_id}.xml"):
            if case.status != "passed":
                test_id, _ = resolve_test_id(case.classname, case.name, file_paths, node_ids)
                passing.discard(test_id)
        covers: dict[str, set[str]] = defaultdict(set)
        for test_id, node_id in coverage:
            if test_id in passing:
                covers[node_id].add(test_id)
        sites = _sites(copied, nodes, scope)
        uncovered_dropped = 0
        if not include_uncovered:
            covered_sites = [site for site in sites if covers.get(site.node_id)]
            uncovered_dropped = len(sites) - len(covered_sites)
            sites = covered_sites
        if max_mutants is not None and max_mutants < len(sites):
            sites = sorted(
                random.Random(seed).sample(sites, max_mutants),
                key=lambda s: (s.path, s.line, s.col_offset, s.operator),
            )
        mutants: list[MutantResult] = []
        for site in sites:
            start = time.perf_counter()
            tests = sorted(covers.get(site.node_id, set()))
            status: Status = "uncovered"
            ochiai = combined = None
            path_hit = False
            error: str | None = None
            if tests:
                file = copied / site.path
                original: bytes | None = None
                try:
                    original = file.read_bytes()
                    lines = original.splitlines(keepends=True)
                    line = lines[site.line - 1]
                    lines[site.line - 1] = (
                        line[: site.col_offset]
                        + site.mutated.encode("utf-8")
                        + line[site.end_col_offset :]
                    )
                    file.write_bytes(b"".join(lines))
                    outcome = runner.run(trigger="bench", selection=tests)
                    if outcome.error:
                        raise RuntimeError(outcome.error)
                    if outcome.totals["failed"] or outcome.totals["errors"]:
                        status = "detected"
                        ochiai, combined, path_hit = _ranks(state, site.node_id, outcome.failures)
                        if config is not None:
                            from encomm_synapse.bench_diagnosis import measure

                            mutant_info = {**asdict(site), "tests_run": tests, "status": status}
                            for mode in modes:
                                diagnosis_started = time.perf_counter()
                                try:
                                    diagnosis_records.append(
                                        measure(
                                            copied,
                                            state,
                                            report_dir,
                                            mutant_info,
                                            original,
                                            config,
                                            mode,
                                            before_diagnosis,
                                        )
                                    )
                                except Exception as exc:
                                    diagnosis_records.append(
                                        {
                                            "mutant_id": site.id,
                                            "mode": mode,
                                            "status": "error",
                                            "winner_verdict": None,
                                            "root_found": False,
                                            "fixed": False,
                                            "restores_original": False,
                                            "model_calls": None,
                                            "usage": {},
                                            "tokens": None,
                                            "seconds": time.perf_counter() - diagnosis_started,
                                            "verification_timings": [],
                                            "error": redact(str(exc), secrets(config)),
                                        }
                                    )
                    else:
                        status = "survived"
                except Exception as exc:
                    message = f"{type(exc).__name__}: {exc}"
                    status, error = "error", redact(message, secrets(config)) if config else message
                finally:
                    if original is not None:
                        file.write_bytes(original)
                    with Store(db_path(state)) as store:
                        store.restore_benchmark_snapshot(statuses, coverage)
            mutants.append(
                MutantResult(
                    site.id,
                    site.path,
                    site.node_id,
                    site.line,
                    site.operator,
                    site.original,
                    site.mutated,
                    status,
                    ochiai,
                    combined,
                    path_hit,
                    tests,
                    int((time.perf_counter() - start) * 1000),
                    error,
                )
            )
        diagnosis_summary = None
        if config is not None:
            from encomm_synapse.bench_diagnosis import summarize

            diagnosis_summary = summarize(diagnosis_records, modes)
        report = BenchReport(
            bench_id,
            report_dir,
            baseline.totals,
            mutants,
            _summary(mutants),
            include_uncovered,
            uncovered_dropped,
            diagnosis_summary,
        )
        _write_reports(report)
        return report
    finally:
        if copied.exists():
            shutil.rmtree(copied)
