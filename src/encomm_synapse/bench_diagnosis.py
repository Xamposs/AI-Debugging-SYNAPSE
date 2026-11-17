"""Run and summarize diagnosis measurements for detected mutants."""

from __future__ import annotations

import ast
import io
import re
import shutil
import tempfile
import time
import tokenize
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from encomm_synapse import proc
from encomm_synapse.diagnosis.consensus import diagnose
from encomm_synapse.diagnosis.verify import patch_paths
from encomm_synapse.llm.config import LlmConfig, mode_options, select_mode


def expected_calls(config: LlmConfig, mode: str, max_mutants: int) -> int:
    """Return the maximum requests, including retries, reviews and arbitration."""
    options = mode_options(config)
    modes = (
        [name for name, info in options.items() if info["available"]]
        if mode == "compare"
        else [select_mode(config) if mode == "consensus" else select_mode(config, mode)]
    )
    return max_mutants * sum(int(options[name]["max_calls"]) for name in modes)


def _function_source(source: str, identity: str) -> str | None:
    """Find a Python definition by its graph qualname and duplicate ordinal."""
    qualifier = identity.partition("::")[2]
    match = re.fullmatch(r"(.+?)(?:#(\d+))?", qualifier)
    if not match:
        return None
    target = match.group(1)
    ordinal = int(match.group(2) or "1")
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    definitions: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + child.name
                if name == target:
                    definitions.append(child)
                visit(child, name + ".")
            else:
                visit(child, prefix)

    visit(tree, "")
    definitions.sort(key=lambda node: (node.lineno, node.col_offset))
    if ordinal > len(definitions):
        return None
    definition = definitions[ordinal - 1]
    first = min([definition.lineno, *(decorator.lineno for decorator in definition.decorator_list)])
    return "".join(source.splitlines(keepends=True)[first - 1 : definition.end_lineno])


def _source_tokens(source: str) -> list[tuple[int, str]]:
    """Ignore formatting whitespace without erasing whitespace inside literals."""
    ignored = {tokenize.INDENT, tokenize.DEDENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENDMARKER}
    return [
        (token.type, token.string)
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type not in ignored
    ]


def _restores_original(
    root: Path, scratch: Path, patch: str, path: str, node_id: str, original: bytes
) -> bool:
    paths = patch_paths(patch)
    if not paths or path not in paths:
        return False
    scratch.mkdir(parents=True, exist_ok=False)
    try:
        for name in paths:
            source = (root / name).resolve()
            target = (scratch / name).resolve()
            if not source.is_relative_to(root) or not target.is_relative_to(scratch):
                return False
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        with tempfile.NamedTemporaryFile(
            prefix="synapse-patch-", dir=scratch, delete=False
        ) as file:
            file.write(patch.encode("utf-8"))
            patch_file = file.name
        for flags in (["--check"], []):
            outcome = proc.run(
                ["git", "apply", *flags, "--", patch_file],
                cwd=scratch,
                capture_output=True,
                check=False,
            )
            if outcome.returncode:
                return False
        restored = scratch / path
        if not restored.is_file():
            return False
        before = _function_source(original.decode("utf-8"), node_id)
        after = _function_source(restored.read_bytes().decode("utf-8"), node_id)
        return (
            before is not None
            and after is not None
            and _source_tokens(before) == _source_tokens(after)
        )
    except (OSError, UnicodeError, tokenize.TokenError, IndentationError):
        return False
    finally:
        shutil.rmtree(scratch)


def _tokens(usage: dict[str, int]) -> int | None:
    if "total_tokens" in usage:
        return usage["total_tokens"]
    values = [
        usage[key]
        for key in ("input_tokens", "output_tokens", "prompt_tokens", "completion_tokens")
        if key in usage
    ]
    return sum(values) if values else None


def measure(
    root: Path,
    state: Path,
    report_dir: Path,
    mutant: dict[str, Any],
    original: bytes,
    config: LlmConfig,
    mode: str,
    callback: Callable[[dict[str, Any]], None] | None,
) -> dict[str, Any]:
    """Diagnose one detected mutant and inspect the winner's canonical patch."""
    if callback is not None:
        callback({**mutant, "mode": mode, "work_root": str(root), "work_state": str(state)})
    started = time.perf_counter()
    result = diagnose(
        root, state, config, mode=select_mode(config) if mode == "consensus" else mode
    )
    seconds = time.perf_counter() - started
    answers = result["answers"]
    winner: dict[str, Any] = next(
        (item for item in reversed(answers) if item["role"] == result["winner"]), {}
    )
    patch_path = result.get("patch_path")
    patch = Path(patch_path).read_bytes().decode("utf-8") if patch_path else ""
    usage: dict[str, int] = {}
    for answer in answers:
        for name, amount in answer.get("usage", {}).items():
            usage[name] = usage.get(name, 0) + amount
    token_counts = [_tokens(answer.get("usage", {})) for answer in answers]
    known_tokens = [amount for amount in token_counts if amount is not None]
    return {
        "mutant_id": mutant["id"],
        "mode": mode,
        "status": result["status"],
        "winner_verdict": winner.get("verdict"),
        "root_found": result.get("root_cause_node") == mutant["node_id"],
        "fixed": winner.get("verdict") in {"fixed", "fixed_with_repro"},
        "restores_original": _restores_original(
            root,
            report_dir / ("check-" + result["id"]),
            patch,
            mutant["path"],
            mutant["node_id"],
            original,
        ),
        "model_calls": sum(answer.get("model_calls", 0) for answer in answers),
        "usage": usage,
        "tokens": sum(known_tokens) if known_tokens else None,
        "seconds": seconds,
        "verification_timings": [
            {key: answer.get(key) for key in ("role", "round", "copy_ms", "index_ms", "tests_ms")}
            for answer in answers
        ],
    }


def summarize(records: list[dict[str, Any]], modes: list[str]) -> dict[str, Any]:
    """Calculate rates, means, status distributions, and pairwise differences."""
    summaries: dict[str, Any] = {}
    for mode in modes:
        items = [item for item in records if item["mode"] == mode]
        count = len(items)
        values = [item["tokens"] for item in items if item.get("tokens") is not None]
        calls = [item["model_calls"] for item in items if item.get("model_calls") is not None]
        summaries[mode] = {
            "mutants": count,
            **{
                key + "_rate": sum(bool(item[key]) for item in items) / count if count else None
                for key in ("fixed", "root_found", "restores_original")
            },
            "mean_calls": sum(calls) / len(calls) if calls else None,
            "mean_tokens": sum(values) / len(values) if values else None,
            "mean_seconds": sum(item["seconds"] for item in items) / count if count else None,
            "status_distribution": dict(sorted(Counter(item["status"] for item in items).items())),
        }
    comparison: dict[str, Any] = {}
    if len(modes) > 1:
        comparison = {
            "per_mutant": {
                mutant: {
                    item["mode"]: {"status": item["status"], "verdict": item.get("winner_verdict")}
                    for item in records
                    if item["mutant_id"] == mutant
                }
                for mutant in sorted({str(item["mutant_id"]) for item in records})
            }
        }
    return {"modes": summaries, "comparison": comparison, "mutants": records}
