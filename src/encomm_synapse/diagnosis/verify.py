"""Apply an untrusted patch only in an isolated copy and measure test outcomes."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path, PurePosixPath
from typing import Any

from encomm_synapse.analysis import current_test_state, is_test_node, select_tests
from encomm_synapse.bench import _ignore
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.paths import db_path
from encomm_synapse.runner import adapters
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.store import Store


def _contains_secret(root: Path, values: tuple[str, ...]) -> bool:
    """Avoid copying configured credentials from a target into diagnosis artifacts."""
    needles = [value.encode("utf-8") for value in values if value]
    if not needles:
        return False
    overlap = max(len(value) for value in needles) - 1
    for current, directories, files in os.walk(root, followlinks=False):
        ignored = _ignore(current, directories + files)
        directories[:] = [name for name in directories if name not in ignored]
        for name in files:
            if name in ignored:
                continue
            with (Path(current) / name).open("rb") as stream:
                previous = b""
                while chunk := stream.read(65536):
                    data = previous + chunk
                    if any(needle in data for needle in needles):
                        return True
                    previous = data[-overlap:] if overlap else b""
    return False


def _test_path(path: str) -> bool:
    pure = PurePosixPath(path)
    name = pure.name.lower()
    parts = {part.lower() for part in pure.parts[:-1]}
    return bool(
        parts & {"test", "tests", "__tests__", "spec", "specs"}
        or name == "conftest.py"
        or name.startswith("test_")
        or name.endswith(
            (
                "_test.py",
                "_test.go",
                "_test.rb",
                "_spec.rb",
                "test.java",
                "tests.java",
                "test.kt",
                "tests.cs",
            )
        )
        or ".test." in name
        or ".spec." in name
    )


def patch_paths(patch: str) -> list[str] | None:
    """Parse a conservative subset of Git unified diffs; reject ambiguous paths and symlinks."""
    if not patch.strip() or "GIT binary patch" in patch or " mode 120000" in patch:
        return None
    if "diff --git " not in patch:
        lines = patch.splitlines()
        headers: list[str] = []
        for index, line in enumerate(lines[:-1]):
            if not line.startswith("--- ") or not lines[index + 1].startswith("+++ "):
                continue
            old = line[4:].split("\t", 1)[0]
            new = lines[index + 1][4:].split("\t", 1)[0]
            path = old[2:] if old.startswith("a/") else new[2:] if new.startswith("b/") else ""
            if (
                not path
                or old not in {"a/" + path, "/dev/null"}
                or new
                not in {
                    "b/" + path,
                    "/dev/null",
                }
            ):
                return None
            headers.extend([f"diff --git a/{path} b/{path}", line, lines[index + 1]])
        if not headers:
            return None
        return patch_paths("\n".join(headers))
    paths: list[str] = []
    current: str | None = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            match = re.fullmatch(r"diff --git a/([^\s]+) b/([^\s]+)", line)
            if match is None or match.group(1) != match.group(2):
                return None
            current = match.group(1)
            pure = PurePosixPath(current)
            if (
                pure.is_absolute()
                or ".." in pure.parts
                or ".git" in (part.lower() for part in pure.parts)
                or "\\" in current
                or ":" in current
            ):
                return None
            paths.append(current)
        elif line.startswith(("--- ", "+++ ")):
            name = line[4:].split("\t", 1)[0]
            if current is None or name not in {"a/" + current, "b/" + current, "/dev/null"}:
                return None
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            return None
    return paths or None


def verify_patch(
    root: Path,
    state: Path,
    directory: Path,
    role: str,
    round_number: int,
    patch: str,
    *,
    timeout: float,
    keep_work: bool = False,
    secret_values: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Return a verdict backed by selected tests, never applying a patch to the target."""
    deadline = time.monotonic() + timeout
    if not patch.strip():
        return {"verdict": "empty", "output": ""}
    paths = patch_paths(patch)
    if paths is None:
        return {"verdict": "does_not_apply", "output": "unsupported or unsafe diff"}
    with Store(db_path(state)) as store:
        nodes = store.nodes()
        baseline = store.test_statuses()
    known_test_paths = {node.path for node in nodes if is_test_node(node)}
    if any(_test_path(path) or path in known_test_paths for path in paths):
        return {"verdict": "rejected_test_edit", "output": "patch touches a test file"}
    git = adapters.resolve_tool("git")
    if not git:
        return {"verdict": "unverified", "output": "git not found"}
    root = root.resolve()
    directory = directory.resolve()
    if directory == root or directory.is_relative_to(root):
        return {"verdict": "unverified", "output": "diagnosis directory is inside target"}
    if role not in {"a", "b", "arbiter"} or round_number < 0:
        return {"verdict": "unverified", "output": "invalid verification identity"}
    work = directory / f"work-{role}-{round_number}"
    work_state = directory / f"work-{role}-{round_number}-state"
    try:
        if _contains_secret(root, secret_values):
            return {"verdict": "unverified", "output": "target contains configured credentials"}
        shutil.copytree(root, work, ignore=_ignore)
        if time.monotonic() >= deadline:
            return {"verdict": "unverified", "output": "verification time budget exceeded"}
        for path in paths:
            target = (work / path).resolve()
            if not target.is_relative_to(work):
                return {"verdict": "does_not_apply", "output": "diff path escapes work copy"}
        for command in ([*git, "apply", "--check", "-"], [*git, "apply", "-"]):
            result = subprocess.run(
                command,
                cwd=work,
                input=patch.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=max(0.1, deadline - time.monotonic()),
                check=False,
            )
            if result.returncode:
                return {
                    "verdict": "does_not_apply",
                    "output": result.stdout.decode("utf-8", "replace")[-4000:],
                }
        changed = [node.id for node in nodes if node.path in paths and node.kind != "file"]
        failing = {str(item["test_id"]) for item in current_test_state(state).failures}
        selected = sorted(failing | set(select_tests(state, changed).test_ids))
        if not failing or not selected:
            return {"verdict": "unverified", "output": "no previously failing tests are known"}
        Indexer(work, work_state).index()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"verdict": "unverified", "output": "verification time budget exceeded"}
        save_config(work_state, TestConfig(timeout_s=remaining))
        extra = [work, *([work / "src"] if (work / "src").is_dir() else [])]
        summary = TestRunner(
            work, work_state, extra_pythonpath=extra, excluded_env_values=secret_values
        ).run(trigger="diagnosis", selection=selected)
        with Store(db_path(work_state)) as store:
            after = store.test_statuses()
        log_path = work_state / f"test-{summary.run_id}.log"
        output = (
            log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            if log_path.is_file()
            else ""
        )
        if summary.error or any(test_id not in after for test_id in selected):
            return {
                "verdict": "unverified",
                "output": summary.error or "selected tests did not all run",
                "test_output": output,
            }
        bad = {test_id for test_id in selected if after[test_id] in {"failed", "error"}}
        regressions = {test_id for test_id in bad if baseline.get(test_id) == "passed"}
        fixed = {test_id for test_id in failing if after.get(test_id) == "passed"}
        if regressions:
            verdict = "regressed"
        elif fixed == failing and not bad:
            verdict = "fixed"
        elif fixed:
            verdict = "partial"
        else:
            verdict = "no_effect"
        return {"verdict": verdict, "output": output, "tests": selected}
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"verdict": "unverified", "output": str(exc)}
    finally:
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)
            shutil.rmtree(work_state, ignore_errors=True)
